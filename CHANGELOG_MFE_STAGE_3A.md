# ParmTrade MFE Stage 3A Changelog

## Scope

Stage 3A fixes zero-excursion semantics in `mfe_path.calculate_excursion_path()` only.
Scanner decisions, candidate eligibility/lifecycle, Stage 2 analytics, WATCH/CONFIRMED,
score, opportunity type, market phase and TP/SL behavior are unchanged.

## Changes

- Added explicit `ENTRY_ANCHOR` as the time-zero extrema candidate.
- Zero favorable excursion now reports MFE price/time/source at the entry anchor.
- Zero adverse excursion now reports MAE price/time/source at the entry anchor.
- Added `mfeSource` and `maeSource` (`ENTRY_ANCHOR` or `CANDLE`).
- Added `sameEntryAnchorMfeMaeExtreme`.
- `sameCandleMfeMaeExtreme` is now true only for actual 15m candle extrema.
- Entry-anchor/candle extreme order is deterministic and reported via
  `mfeBeforeMae` / `maeBeforeMfe`.
- Entry-anchor MFE now sets `preMfeMaePct=0`, `preMfeWorstPrice=entryPrice`.
- Added `preMfeIncludesMfeCandleIntrabarUnknown`.
- Added `givebackAvailable`.
- Zero/non-positive MFE now has null giveback metrics while retaining diagnostic
  `postMfeWorstDirectionalReturnPct`.
- `giveback_summary.json` now reports `N`, `givebackAvailableN`,
  `givebackUnavailableN`, and computes giveback statistics only from available rows.
- Added `NO_FAVORABLE_EXCURSION` time-to-MFE bucket.
- Bumped MFE path artifact version from `1.0` to `1.1`.
- Added `entryAnchorSemantics=ZERO_EXCURSION_AT_SIGNAL_TIME` to the manifest.

## Regression

- Existing numeric `mfePct` / `maePct` contract remains unchanged.
- 18 targeted Stage 3A tests added.
- Full suite: 563/563 PASS.
