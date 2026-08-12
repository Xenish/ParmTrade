# ParmTrade MFE Stage 3 — Changelog

## Added

- `mfe_path.py`
- direction-aware 4h MFE/MAE path engine
- earliest MFE/MAE timing at 15m candle-boundary resolution
- +1/+2/+3/+5% milestone first-hit tracking
- milestone continuation probabilities
- milestone transition-time metrics
- pre-MFE MAE
- post-MFE giveback in percentage points and relative peak percent
- end-of-horizon MFE retention and retention classes
- time-to-MFE buckets
- +1% speed buckets and later milestone hit rates
- OI path subgroup report
- variant path comparison
- `mfe_path/` artifact family
- FULL_RUN and EVALUATION_ONLY integration using the shared evaluation candle cache
- 37 Stage-3-specific regression/integration tests

## Changed

- `main.py`: additive Stage-3 integration only
- `test_main.py`: FULL_RUN artifact expectations include `mfe_path`
- `test_candidate_variants.py`: EVALUATION_ONLY candidate test now verifies evaluated path artifacts; no-candidate compatibility test verifies absence of `mfe_path`

## Not changed

- candidate thresholds
- legacy filters
- WATCH/CONFIRMED
- scores
- opportunity type
- market phase
- TP/SL engine
- LIVE ranking/decision behavior
