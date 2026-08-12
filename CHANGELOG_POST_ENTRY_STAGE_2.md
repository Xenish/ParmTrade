# CHANGELOG — Post-Entry Stage 2

## Added

- `feature_snapshot.py`
- filter-neutral 15m/candle-shape/hourly/OI current-time calculation helpers
- strict shared feature-core contract and JSON validation
- recursive future/decision leakage guard
- canonical feature-core hash utility
- `fixtures/post_entry_stage2_scanner_parity_v1.json`
- `test_feature_snapshot.py`
- `test_post_entry_stage2.py`
- Stage-2 implementation documentation

## Changed

- `main.py` feature calculation and legacy candidate decision boundaries separated.
- Legacy phase-1 request/gate order preserved, including deferred candle-shape parsing.
- `analyze_symbol(..., phase_1=...)` remains compatible with legacy manually constructed phase-1 contexts via deterministic reconstruction fallback.
- OI observation calculation separated from legacy uncertain decision.
- Legacy matched result raw feature fields now source values from shared feature core.
- `test_post_entry_stage1.py`: Stage-1-only `main.py` byte-hash assertion removed because Stage 2 intentionally refactors `main.py`; all Stage-1 domain/core/fixture protections remain. Pre-refactor `main.py` SHA is frozen in Stage-2 parity fixture.

## Unchanged

- LONG scanner thresholds
- WATCH/CONFIRMED logic
- legacy score math
- shadow score math
- opportunityType
- marketPhase
- lifecycle semantics
- candidate variants
- outcome/MFE/MAE semantics
- TP/SL semantics
- MarketStructure V1.1 math
- API request short-circuit semantics
- Stage 0 semantic hash
- Stage 1 domain package and contract fixture

## Not added

- tracker/scheduler
- post-entry runtime
- feature path artifact
- future labels
- reversal short
- dynamic exit / TP-SL policy


## Review Hardening

- OI helper tek sample için fabricated `0.0%` üretmez; `openInterestChange1hPct=None`.
- `oiDataAvailable` raw sample availability, yeni `oiChangeAvailable` hesaplanabilir change availability anlamına gelir.
- `oiSampleCount` shared core internal contract'ına eklendi.
- Future leakage guard normalized semantic families (`future`, `remaining`, MFE/MAE, outcome/excursion, TP/SL/take-profit/stop-loss) için genişletildi.
- Builder bütün declared core field'larını her output'ta taşır; missing observation `None` olarak görünür.
- `dataQuality=COMPLETE` major observation ailelerini ve empty `missingFeatures` contract'ını zorunlu kılar.
- `PARTIAL` explicit missing reason ve availability/reason consistency gerektirir.
- Candle temporal invariant: `signalCandleCloseTime < analysisTimeMs`.
- OI temporal invariant: `openInterestLatestTimestamp <= openInterestCutoffTime <= analysisTimeMs`.
- Legacy scanner output ve logical request parity değişmedi.
