# CHANGELOG — Post-Entry Stage 6

## Stage 6 — Future Research Label Builder

Added an offline, deterministic future-label layer without changing the LONG scanner or Stage 0–5 runtime.

### Added

- `post_entry_research/future_label_config.py`
- `post_entry_research/label_math.py`
- `post_entry_research/future_label_artifacts.py`
- `post_entry_research/future_labels.py`
- `post_entry_stage6.py`
- Stage-6 frozen fixture and semantic tests

### Label families

- fixed 15/30/60/120/240-minute LONG/SHORT MFE/MAE and close returns
- remaining tracked-path LONG/SHORT outcomes
- future +1/+2/+3 LONG and SHORT threshold-hit observation primitives
- final lifecycle peak/trough and additional running extrema
- future giveback / additional giveback risk
- per-family quality and coverage metadata

### Safety / integrity

- Stage-4 and Stage-5 source artifacts remain immutable
- zero market/API calls
- current snapshot is excluded from future bars
- incomplete fixed horizons never emit numeric ground truth
- horizons beyond original T+240 are explicitly UNAVAILABLE
- exact LONG/SHORT symmetry validation
- source SHA binding and cross-artifact identity validation
- feature payload copy prevention
- deterministic/idempotent label JSONL store

### Regression

Stage-2 and Stage-3 historical scope tests were updated only to express the now-correct one-way dependency invariant: Stage-6 may exist globally, but Stage-2/3 modules must not import it. No production math or request behavior changed.

## Stage 6A — Source-Schedule Binding & Summary Integrity Hardening

### Fixed

- Stage-6 interval/tracked-horizon config can no longer silently reinterpret the frozen Stage-4/5 15m/240m source schedule.
- Added explicit `PostEntryFutureLabelSourceScheduleMismatch` and one-way source-schedule binding validation.
- `load_and_validate_stage6_outputs()` now reconstructs the canonical summary from durable validated label rows and exact file hashes, then requires exact equality with persisted summary.
- Future-label thresholds must be finite and positive at config construction time; NaN/±Inf are rejected before hashing.

### Preserved

- default 15m/240m future-label bytes and hashes
- future excursion, close-return, coverage, threshold-hit, peak/trough/giveback math
- Stage-4/5 source bytes and Stage-5 marketPhaseVersion hardening
- zero-API and one-way dependency isolation

### Packaging

- removed test-generated `historical_runs/*__run-*`, `.pytest_cache`, and `__pycache__` from the delivery set
- regenerated SHA manifest from the physical clean package contents
