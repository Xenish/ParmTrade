# ParmTrade MFE Stage 3A — Implementation Report

## Result

Stage 3A is implemented as a narrow semantic correction to MFE path analytics.
No scanner or trading-decision logic was modified.

## Root cause

Stage 3 selected future candle extrema first, then clamped favorable/adverse
percentages to zero. When all future highs/lows remained on the non-excursion
side of the entry price, the percentage correctly became zero but the associated
price/time still pointed to a future candle. This created an inconsistent path
contract.

## New extrema model

The entry point is now an explicit extrema candidate:

```text
time   = signalTimeMs
price  = signalPrice
source = ENTRY_ANCHOR
```

A future candle replaces this anchor only if it produces a strictly positive
favorable excursion or strictly negative adverse excursion.

### Zero favorable excursion

- `mfePct = 0`
- `mfePrice = signalPrice`
- `mfeReachedAt = signalTimeUtc derived from signalTimeMs`
- `mfeCandleOpenTime = null`
- `mfeCandleCloseTime = null`
- `timeToMfeMinutes = 0`
- `mfeSource = ENTRY_ANCHOR`

### Zero adverse excursion

Symmetric fields are emitted with `maeSource = ENTRY_ANCHOR` and
`timeToMaeMinutes = 0`.

## Order semantics

- MFE anchor + later MAE candle => MFE is before MAE.
- MAE anchor + later MFE candle => MAE is before MFE.
- Both anchor => before flags are null and `sameEntryAnchorMfeMaeExtreme=true`.
- `sameCandleMfeMaeExtreme=true` only when both extrema are on the same real
  15m candle.

## pre-MFE semantics

If MFE is the entry anchor there is no future candle before MFE:

- `preMfeMaePct = 0`
- `preMfeWorstPrice = entryPrice`
- `preMfeIncludesMfeCandleIntrabarUnknown = false`

For candle-based MFE the existing inclusive/conservative computation is retained
and the clarity field is `true`.

## Giveback semantics

`givebackAvailable = mfePct > 0`.

If MFE is zero/non-positive:

- `givebackAvailable=false`
- `maxGivebackFromMfePctPoints=null`
- `maxGivebackFromMfeRelativePct=null`

`postMfeWorstDirectionalReturnPct` remains available as a diagnostic metric.

`giveback_summary.json` now reports available/unavailable counts and only uses
available rows for mean/median/p75 giveback.

## Time-to-MFE buckets

Zero-favorable-excursion records are assigned to:

```text
NO_FAVORABLE_EXCURSION
```

They are not included in `0-15m` even though `timeToMfeMinutes=0`.

## Compatibility

Numeric MFE/MAE stays aligned with the legacy candidate excursion function.
The fix changes only zero-excursion path price/time/source/order/pre-MFE/giveback
semantics plus additive reporting fields.

## Tests

- Stage 3 path tests: 55/55 PASS (37 existing + 18 new).
- Entire project: 563/563 PASS.
- Python compilation: PASS.
