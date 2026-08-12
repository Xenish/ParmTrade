# MFE Aşama 1A — EVALUATION_ONLY Candidate Variant Desteği

Bu düzeltme MFE Aşama 1'in kabul edilmiş Candidate Variant Engine'ini değiştirmez.
Yalnız Stage 20 `SCAN_ONLY → EVALUATION_ONLY` workflow'unda source run candidate lifecycle
outcome ve excursion'larının değerlendirilmesini ekler.

## Kontrat

Source candidate artifact varsa:

```text
candidate_variants/
├── manifest.json
├── PRICE_1H_MIN_1_0/lifecycle_history.json
├── PRICE_1H_MIN_1_5/lifecycle_history.json
└── PRICE_1H_MIN_2_0/lifecycle_history.json
```

EVALUATION_ONLY her variant'ı ayrı record set olarak yükler ve outcome evaluation'a dahil eder.

Immutable alanlar:

```text
signalId
signalPrice
signalTimeMs
parentBaselineVariantLifecycleId
entryDelayFromBaselineMinutes
baselineLineageStatus
initialSnapshot
```

Legacy lifecycle, snapshot ve candidate outcome evaluation aynı run-local
`evaluation_candle_cache_scope()` içinde çalışır.

Output additive:

```text
candidate_variants/
├── manifest.json
├── summary.json
├── PRICE_1H_MIN_1_0/lifecycle_history.json
├── PRICE_1H_MIN_1_5/lifecycle_history.json
└── PRICE_1H_MIN_2_0/lifecycle_history.json
```

Source run immutable kalır. Candidate artifact yoksa eski EVALUATION_ONLY davranışı aynen korunur.
