# Candidate Eligibility V2 Changelog

Date: 2026-08-10

## Production behavior

- Candidate minimum `priceChange1hPct` increased from `1.0` to `1.5`.
- Added independent `atrPct1h >= 1.0` eligibility gate.
- Preserved `normalizedMove1h >= 1.0`, RVOL, OI and the remaining legacy gates.
- Preserved `CONFIRMED_MIN_PRICE_CHANGE_1H_PCT = 1.5`.
- Added the distinct production rejection reason `atrPct1hTooLow`.
- Bumped `modelVersion` to `1.4.0` and candidate eligibility to `candidate-prod-v2`.

## Lifecycle migration

- Active lifecycle state created under an older eligibility version is not reused.
- The old lifecycle is closed as `EXPIRED` with `ELIGIBILITY_VERSION_CHANGED`.
- A currently eligible symbol starts a fresh V2 lifecycle with the current `firstSeenAt` and `signalPrice`.
- Historical records remain available and are tagged as the legacy eligibility version when needed.

## Research and artifacts

- Post-entry eligibility, collection, transitions and release thresholds now carry the ATR gate and eligibility version.
- Active candidate variants are `PRICE_1H_MIN_1_5` (`BASELINE`) and `PRICE_1H_MIN_2_0` (`SHADOW`).
- `PRICE_1H_MIN_1_0` remains loadable as `LEGACY_RESEARCH_BASELINE`; it is not an active production variant.
- Added V2 scanner parity and Stage 0 baseline fixtures. Older fixtures remain frozen compatibility evidence.
- Release contract is `1.1.0 / PRODUCTION_DECISION_CHANGE`; Stage 8 research promotion remains `RESEARCH_ONLY`.

## Explicitly unchanged

- Downside Rule A/B behavior
- Risk-score production veto behavior
- Decision Engine behavior
- TP/SL behavior

