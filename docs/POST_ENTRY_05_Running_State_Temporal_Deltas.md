# ParmTrade — Post-Entry Stage 5
## Running State, MFE/MAE, Giveback & Temporal Deltas

## 1. Responsibility boundary

Stage 5 consumes the immutable Stage-4 current-time feature path and produces a separate causal/history-derived artifact:

```text
post_entry_feature_path.jsonl        # Stage 4, immutable current-time truth
                +
post_entry_market_structure_raw.jsonl
                ↓
        Stage-5 offline pass
                ↓
post_entry_derived_path.jsonl        # causal state known by each T
post_entry_derived_summary.json
```

Stage 5 never overwrites Stage-4 rows and performs no Binance/market API acquisition.

## 2. Versions/config

```text
POST_ENTRY_DERIVED_SCHEMA_VERSION = 1.1
POST_ENTRY_DERIVED_ENGINE_VERSION = 1.1-shadow
Default interval                  = 15m
Default delta windows             = 15m, 30m, 60m
Default config hash               = 840e66a84800dfae160f580291108cf76d886fda68a4639f410902460c3927db
```

The config is immutable and hashable so a derived path can be reproduced from the same Stage-4 inputs.

## 3. Causal input contract

Before derivation, Stage-5 re-opens Stage-4 artifacts using their durable validators and rechecks feature↔raw MarketStructure reconciliation. Invalid Stage-4 data is a hard failure.

Rows are grouped by `lifecycleId`, ordered by `analysisTimeMs`, and only T0..T history is visible while building T.

## 4. T0 entry anchor

At T0:

```text
currentReturnPct                  = 0
runningMfePct                     = 0
runningMaePct                     = 0
runningPeakPrice                  = entryPrice
runningTroughPrice                = entryPrice
runningPeakSource                 = ENTRY_ANCHOR
runningTroughSource               = ENTRY_ANCHOR
givebackFromPeakPctPoints         = 0
givebackRatio                     = null
bars/minutesSinceRunningPeak      = 0
bars/minutesSinceRunningTrough    = 0
newRunningHighThisBar             = false
newRunningLowThisBar              = false
```

The Stage-4 T0 `latestClosed15mBar` is the signal candle that closed before entry and is deliberately excluded from post-entry excursion.

## 5. T+15 onward running excursion

For each new closed post-entry 15m bar:

```text
favorableReturn = (bar.high / entryPrice - 1) * 100
adverseReturn   = (bar.low  / entryPrice - 1) * 100

runningMfePct = max(previousMfe, favorableReturn, 0)
runningMaePct = min(previousMae, adverseReturn, 0)
```

Strict high/low comparison is used for `newRunningHighThisBar` / `newRunningLowThisBar`.

No intrabar second is invented. Peak/trough records store:

- `ObservedAtMs` = the snapshot time by which the extreme is known,
- the source candle's open/close time bounds,
- source = `ENTRY_ANCHOR` or `CANDLE`.

## 6. Current return and giveback

```text
currentReturnPct = (analysisPrice / entryPrice - 1) * 100
givebackFromPeakPctPoints = runningMfePct - currentReturnPct
```

When `runningMfePct > 0`:

```text
givebackRatio       = givebackFromPeakPctPoints / runningMfePct
givebackRelativePct = givebackRatio * 100
peakRetentionRatio  = currentReturnPct / runningMfePct
```

`givebackRatio > 1` is valid and intentionally preserved because it represents a full reversal beyond the entry price.

## 7. Running-state sequence invariants

Lifecycle validation enforces:

- MFE >= 0 and never decreases,
- MAE <= 0 and never increases,
- running peak price never decreases,
- running trough price never increases,
- peak >= entry/current price,
- trough <= entry/current price,
- giveback formulas are internally consistent,
- T0 is the exact entry anchor,
- lifecycle identity/time order is deterministic and duplicate-free.
- `runningStateHistoryComplete` is causal and sticky: once a required post-entry bar is missing, it stays `false` for the rest of that lifecycle.
- a running-state history gap forces `derivedQuality.runningState = PARTIAL` and `RUNNING_STATE_HISTORY_INCOMPLETE`.

## 8. Exact-time deltas

Default windows:

```text
15m
30m
60m
```

For current snapshot T, Stage-5 looks for an exact snapshot at `T-window`. It never uses a nearer row and never forward-fills.

If the exact source row is absent:

```text
available     = false
missingReason = MISSING_EXACT_PRIOR_SNAPSHOT
values        = null
```

Tracked numeric families include price momentum, normalized move, RVOL, taker/CVD, OI, funding, EMA distance, legacy/shadow scores, and 15m/1h S/R distance metrics.

## 9. OI and missing-data safety

An OI delta is calculated only when both current and historical Stage-4 observations have a usable OI change. Missing/unusable OI remains `null`; zero is never fabricated.

Quality is family-specific so missing OI does not invalidate running MFE/MAE or unrelated price/RVOL deltas.

## 10. Categorical transitions

The immediate previous scheduled snapshot is compared for:

- trend,
- setupType,
- opportunityType,
- price/RVOL/normalized/OI scanner gates,
- common eligibility lost/regained,
- MarketStructure timeframe status,
- nearest S/R state,
- inside bullish/bearish FVG state.

Raw MarketStructure active IDs are also set-diffed to derive compact added/removed/persisted zone/FVG IDs without embedding full raw engine payloads in Stage-5 rows.

For S/R zones, **active** IDs are sourced only from `supportResistance.supports ∪ supportResistance.resistances`; reconstructed historical `zones` entries in BROKEN/other states are not treated as active. Therefore a support/resistance that leaves the active lists can correctly appear in the `removed` set.

## 11. MarketPhase replay

Stage-4 point-fetch rows intentionally defer accepted/candidate phase. Stage-5 reconstructs the temporal phase because it has lifecycle sequence context.

T0 initializes from the actual legacy timeline truth. T+15 onward uses a dependency-injected adapter that calls the existing production MarketPhase inference and hysteresis helpers. It does not rewrite the phase mathematics.

Important behavior:

- no `FIRST_COMPLETE_OBSERVATION` reset after T0,
- confirmation count persists,
- phase transition happens only according to the existing production state machine,
- a PARTIAL current row does not incorrectly advance accepted phase.
- `marketPhaseHistoryComplete` is tracked separately from point quality.
- if T0 legacy phase state is missing, Stage-5 does **not** fabricate `IGNITION`; phase/candidate/confirmation remain null with `MISSING_T0_MARKET_PHASE_STATE`.
- after any scheduled middle-gap, best-effort replay may continue but `marketPhaseHistoryComplete=false`, quality remains `PARTIAL`, and `MARKET_PHASE_HISTORY_GAP` persists through the lifecycle.

## 12. Derived artifact

Each row is keyed by the same `pathSnapshotId` as Stage 4 and includes:

```text
identity/current analysis price
currentReturnPct
runningState
deltas[15m/30m/60m]
transitions
temporalMarketPhase
derivedQuality
missingDerivedFeatures
```

Forbidden in Stage 5:

```text
future*
remaining*
finalPeak*
shortMfe* / shortMae*
longExitLabel*
flipLabel*
shortOpportunity* / flipOpportunity*
TP/SL outcome
```

The guard is prefix/token-aware: Binance `futures*` fields remain allowed, while future-label families are rejected.

Allowed because they are causal/history-only:

```text
runningMfe
runningMae
runningPeak/runningTrough
giveback
```

## 13. Determinism, persistence and provenance

`post_entry_derived_path.jsonl` uses idempotent identity semantics:

- same `pathSnapshotId` + same payload → already written,
- same ID + different payload → hard error.

A rebuild from identical Stage-4 inputs is byte deterministic.

`post_entry_derived_summary.json` binds:

- Stage-4 feature artifact SHA-256,
- Stage-4 raw MarketStructure SHA-256,
- Stage-5 derived artifact SHA-256,
- config/version and row/lifecycle counts.

## 14. MFE/MAE parity

Stage-5 running extrema are checked against both existing excursion implementations.

Deterministic path A:

```text
Stage5 MFE          7.000000000000006
legacy MFE          7.000000000000001
Stage5 MAE        -10.999999999999998
legacy MAE        -11.0
peak price         107.0
trough price        89.0
```

Deterministic path B (`mfe_path.calculate_excursion_path`):

```text
Stage5 MFE          3.200000000000003
legacy MFE          3.200000000000003
Stage5 MAE         -2.400000000000002
legacy MAE         -2.4000000000000057
peak price          103.2 == legacy 103.2
trough price         97.6 == legacy 97.6
pathStatus           EVALUATED
```

Differences shown above are floating-point representation only and are covered by the existing numerical tolerance.

## 15. Frozen Stage-5 example

`fixtures/post_entry_stage5_derived_v1/` contains only Stage-5 outputs and metadata. It references, rather than copies, the frozen Stage-4 inputs by SHA.

Frozen example:

```text
lifecycle count        1
derived rows          17
final MFE             +0.20%
final MAE             -0.30%
final peak price      100.2
final trough price     99.7
final phase           IGNITION
15m deltas available  16
30m deltas available  15
60m deltas available  13
```

The frozen test revalidates Stage-4 inputs, validates every Stage-5 row and lifecycle sequence, rebuilds current output, and requires exact payload parity with the frozen derived JSONL.

Stage-5 v1.1 additionally re-derives persisted `derivedQuality`, `dataQuality`, and `missingDerivedFeatures` from the row payload. A JSONL mutation cannot silently relabel PARTIAL history as COMPLETE. `temporalMarketPhase` is enum-validated against the production phase family, and an unavailable transition must have all semantic payloads null.

## 16. Scope intentionally deferred

Stage 5 does not implement:

- remaining/future LONG MFE or MAE,
- future giveback,
- reversal SHORT MFE/MAE,
- peak proximity labels,
- LONG_EXIT/SHORT_OPPORTUNITY/FLIP labels,
- dynamic TP/SL or trailing-stop policies,
- ML/classifier/feature-weight changes.

Those remain Stage 6/7 responsibilities.


## Stage 5B persisted validator hardening

The durable derived-record validator additionally enforces two cross-field/type invariants before Stage 6 consumes the JSONL:

1. `temporalMarketPhase.quality == COMPLETE` implies complete phase history and non-null valid `phase`, `candidate`, and `confirmationCount >= 0`. PARTIAL missing-T0/history-gap rows retain their documented null-state semantics.
2. Transition `from` / `to` endpoints are domain typed. Categorical fields (`trend`, `setupType`, `opportunityType`, MarketStructure quality/zone state) are `str | null`; inside-state fields are `bool | null`. Nested mappings/lists are rejected, so future/result payloads cannot be hidden inside transition endpoints.

This is validation-only hardening: Stage-5 builder output and frozen fixture hashes do not change.


## Stage 5C MarketPhase version metadata invariant

Persisted `temporalMarketPhase.marketPhaseVersion` is part of the durable replay provenance contract. If present it must be a non-empty, non-whitespace string. A `COMPLETE` temporal MarketPhase row must always carry a version; PARTIAL rows whose phase state is unavailable may keep it null. This is validator-only hardening and does not change the builder output or frozen fixture hashes.
