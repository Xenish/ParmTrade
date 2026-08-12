# ParmTrade — Post-Entry Stage 6
## Future Research Label Builder

Stage 6 is an **offline ground-truth layer**. It reads the validated Stage-4 current-time feature path and Stage-5 causal derived path, and writes future outcomes to a physically separate artifact:

- `post_entry_future_labels.jsonl`
- `post_entry_future_labels_summary.json`

Stage-4/5 files are read-only. Stage 6 performs zero market/API requests and is not imported by scanner, collector, tracker, scheduler, or Stage-5 derived code.

## Version contract

- `POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION = "1.0"`
- `POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION = "1.0-research"`
- interval: 15m
- tracked horizon: 240m from original lifecycle entry
- fixed horizons: 15m / 30m / 60m / 120m / 240m
- descriptive thresholds: 1% / 2% / 3%

## Source binding

Before label generation:

1. Stage-4 feature/raw artifacts are revalidated and reconciled.
2. Stage-5 derived rows and summary are revalidated.
3. Stage-5 summary's Stage-4 source SHA binding must match the current files.
4. Stage-4 and Stage-5 `pathSnapshotId` order must match exactly.
5. Identity and `analysisPrice` must match for every row.

## Future price window semantics

For snapshot `T`, future price bars are only Stage-4 rows with `analysisTimeMs > T`. The current row/bar is never included.

A fixed horizon H is COMPLETE only when every exact scheduled row `T+15 ... T+H` exists and has usable high/low data. If H exceeds the original lifecycle T+240 boundary, it is UNAVAILABLE. If H is within the boundary but a scheduled row or price extrema is missing, it is PARTIAL and numeric outcome labels remain `null`.

No intrabar ordering is invented. High and low in the same candle can both contribute to MFE/MAE, but Stage 6 never claims which happened first.

## LONG / SHORT symmetry

For reference price P and the same future bars:

- `shortMfePct == -longMaePct`
- `shortMaePct == -longMfePct`
- `shortCloseReturnPct == -longCloseReturnPct`

All COMPLETE frozen fixed horizons are independently parity-tested against the existing `main.directional_excursion_pct()` helper for both LONG and SHORT.

## Remaining tracked path

Each row also describes the remaining path until the original lifecycle T+240 boundary. At T+240:

- remaining minutes = 0
- future bar counts = 0
- remaining LONG/SHORT MFE/MAE = 0
- remaining close returns = 0
- threshold hits are false

When the remaining path length equals a configured fixed horizon, the fixed-horizon and remaining-path outcomes must match exactly.

## Threshold hits

`longThresholdHits` and `shortThresholdHits` describe only additional future movement from the current reference price. The current candle never counts.

The first hit timestamp is the future snapshot `analysisTimeMs` where the threshold was first observable; it is not an invented intrabar hit time.

## Peak / trough labels

These labels use Stage-5 current/final running state:

- final running MFE/MAE
- additional running MFE/MAE remaining
- final peak/trough already observed
- minutes until final peak/trough observation
- whether a new running peak/trough will still be set

If current or final Stage-5 `runningStateHistoryComplete` is false, peak/trough labels become PARTIAL and strict numeric ground-truth fields are `null`.

## Giveback labels

Giveback ground truth requires complete Stage-5 running-state coverage from current snapshot through track end. It produces:

- max giveback through track end
- max giveback ratio through track end
- final giveback
- additional giveback risk after current snapshot

A missing derived row or incomplete causal running history makes this family PARTIAL/null.

## Training separation

Future-label rows contain only identity/reference metadata and target families. Scanner/feature payload such as RVOL, OI, CVD, scores, MarketStructure, opportunityType, or marketPhase is not copied into the Y artifact.

Future research should use:

- **X:** Stage 4 + Stage 5 current/causal fields
- **Y:** Stage 6 future labels

Stage 6 does not create train/test splits, policy decisions, classifier outputs, trading rules, or PnL simulations.

## Known limitation

A 240-minute future label from every post-entry snapshot is **not** available from the current source, because Stage-4 collection ends at original entry T+240. Therefore fixed 240m is COMPLETE only at T0. Supporting true 4h-from-each-snapshot labels would require a separate source-data extension out to T+480.

## Stage 6A hardening — source schedule and summary integrity

Stage-6 `intervalMinutes` / `trackedHorizonMinutes` are bound to the frozen Stage-4/5 source schedule and are **not** resampling controls. Current supported source is 15m / 240m; mismatches hard-fail with `PostEntryFutureLabelSourceScheduleMismatch`.

Persisted Stage-6 summary validation now reconstructs the full canonical summary from durable validated label rows plus exact feature/derived/label file hashes and requires exact equality. Non-negative-but-wrong counters are therefore rejected.

`thresholdsPct` values must be finite and positive at config construction. NaN and infinities cannot reach config hashing or label generation.

Default valid label bytes are unchanged. See `POST_ENTRY_06A_Source_Schedule_Summary_Integrity_Hardening.md` for the focused contract.
