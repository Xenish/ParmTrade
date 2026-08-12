# ParmTrade MFE Stage 3 — Implementation Report

## Status

Stage 3 — MFE Path Analytics has been implemented on top of the accepted Stage 2A baseline.

## Scope

The implementation is analysis/outcome-only. It does not alter:

- candidate thresholds,
- legacy filters,
- WATCH/CONFIRMED,
- legacy or shadow scores,
- opportunity type,
- market phase,
- candidate lifecycle eligibility/continuity,
- TP/SL logic,
- live ranking or production decisions.

## New module

`mfe_path.py`

Main responsibilities:

- direction-aware 4h path calculation from 16 chronological 15m candles,
- MFE/MAE price and earliest candle-boundary timing,
- MFE-vs-MAE order when knowable at 15m resolution,
- +1/+2/+3/+5 percent milestone first-hit timing,
- milestone continuation matrix,
- milestone transition-time statistics,
- pre-MFE adverse excursion,
- post-MFE giveback,
- end-of-horizon MFE retention,
- retention classes,
- time-to-MFE buckets,
- time-to-1% speed buckets,
- OI path subgroups,
- per-variant path comparison,
- immutable artifact writing.

## Integration

### FULL_RUN

Candidate variant outcome evaluation runs first. While `evaluation_candle_cache_scope()` is still active, Stage 3 builds MFE paths from the same evaluated candidate histories and calls the same `get_evaluation_candles()` resolver. This permits cache reuse without a second market-data pipeline.

After candidate and movement-viability artifacts are written, the precomputed path analysis is written to `mfe_path/`.

### SCAN_ONLY

No MFE path evaluation is performed. No new future-candle requests are introduced.

### SCAN_ONLY -> EVALUATION_ONLY

Candidate histories are reset/evaluated as in Stage 1A. Before the shared candle-cache scope closes, Stage 3 calculates path data from the evaluated candidate histories. The evaluation output receives its own `mfe_path/` directory. The source SCAN_ONLY run remains immutable.

If the source has no candidate-variant artifacts, previous EVALUATION_ONLY behavior is preserved and no `mfe_path/` directory is generated.

## Time semantics

Because 15m OHLC does not reveal the exact intrabar time of a high or low, `timeToMfeMinutes`, `timeToMaeMinutes`, and milestone first-hit times mean:

> the earliest completed 15m candle boundary by which the event is known to have occurred.

For example, an event inside the first post-signal 15m candle is reported as 15 minutes, not an invented tick-level timestamp.

The artifact explicitly stores:

- `pathGranularity = "15m"`
- `intrabarOrderKnown = false`
- `intrabarOrderUnknown = true`

If MFE and MAE extrema occur in the same 15m candle, `mfeBeforeMae` and `maeBeforeMfe` are `null`.

## Giveback semantics

The Stage-3 spec requests the MFE candle itself to be included in the post-MFE window. Therefore giveback scans from the MFE candle through the 4h horizon. Since high/low order inside the MFE candle is unknown, each path includes:

`postMfeIncludesMfeCandleIntrabarUnknown = true`

No 1m ambiguity resolution is introduced in Stage 3.

## Data quality

A 4h complete path requires all 16 expected 15m candles aligned to the variant's own `signalTimeMs`.

- due time not reached -> `PENDING`
- missing expected candle -> `PARTIAL`
- invalid/unavailable contract/data -> `DATA_UNAVAILABLE`
- all expected candles available -> `EVALUATED / COMPLETE`

Only COMPLETE/EVALUATED paths enter the main aggregate statistics.

## Variant-specific entry

Every path uses the variant lifecycle's own:

- `signalPrice`
- `signalTimeMs`
- `signalDirection`

Baseline entry price is never substituted for a delayed %1.5 or %2.0 entry.

## Existing excursion regression

When an existing candidate lifecycle already has EVALUATED 4h MFE/MAE, Stage 3 compares the new path result against those values. The path record contains:

- `legacyExcursionMatch`
- `legacyMfePct`
- `legacyMaePct`

The functional validation fixture and tests report zero mismatches.

## Artifacts

`mfe_path/`

- `manifest.json`
- `lifecycle_paths.jsonl`
- `variant_path_summary.json`
- `milestone_hit_rates.json`
- `milestone_continuation.json`
- `milestone_transition_times.json`
- `time_to_mfe_buckets.csv`
- `time_to_1pct_buckets.csv`
- `giveback_summary.json`
- `retention_summary.json`
- `oi_path_subgroups.csv`
- `variant_path_comparison.csv`

The manifest marks the new data as `OUTCOME_ONLY`.

## Tests

- Stage-3-specific tests: 37 / 37 PASS
- Full project suite: 545 / 545 PASS
- Python compile check: PASS

The final delivery ZIP is additionally unpacked and retested before delivery.
