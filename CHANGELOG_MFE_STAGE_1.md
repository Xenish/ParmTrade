# MFE Stage 1 — Candidate Variant Engine

## Amaç

Mevcut `%1.0` mutlak 1h fiyat hareketi filtresini production davranışında değiştirmeden,
aynı batch historical run içinde `%1.0`, `%1.5` ve `%2.0` minimum hareket varyantlarını
ayrı shadow lifecycle'lar olarak üretmek.

## Eklenenler

- `candidate_variants.py`
  - `CANDIDATE_VARIANTS`
  - `evaluate_candidate_variants()`
  - additive snapshot eligibility/evaluation sözleşmesi
  - deterministik variant config hash
  - bağımsız variant lifecycle rebuild
  - baseline lineage ve entry-delay alanları
  - variant artifact writer ve summary
- `main.apply_lifecycle_step()` için default davranışı bozmayan `signal_id_prefix` desteği.
- Batch historical pipeline'a candidate variant rebuild/checkpoint/final evaluation entegrasyonu.
- Aynı evaluation candle cache içinde variant outcome değerlendirmesi.
- `backtest_summary.json` içine additive `candidateVariantSummary`.
- `run_metadata.json` içine additive `candidateVariantEngine` manifesti.
- Timeline matched result'larına additive:
  - `candidateVariantEligibility`
  - `candidateVariantEvaluation`
  - `candidateVariantEngineVersion`
- Yeni artifact ağacı:

```text
candidate_variants/
├── manifest.json
├── timeline.jsonl
├── summary.json
├── PRICE_1H_MIN_1_0/
│   ├── lifecycle_history.json
│   └── summary.json
├── PRICE_1H_MIN_1_5/
│   ├── lifecycle_history.json
│   └── summary.json
└── PRICE_1H_MIN_2_0/
    ├── lifecycle_history.json
    └── summary.json
```

## Lifecycle semantiği

- `%1.0`, `%1.5`, `%2.0` kendi firstSeenAt/signalTime/signalPrice değerleriyle başlar.
- Variant signal ID formatı:

```text
<variantId>:<symbol>:<variantSignalTimeMs>
```

- Shadow lifecycle baseline lifecycle'a şu alanlarla bağlanır:
  - `parentBaselineVariantLifecycleId`
  - `entryDelayFromBaselineMinutes`
  - `baselineLineageStatus`
- `PARTIAL` snapshot aktif variant state'i korur; yeni variant lifecycle başlatmaz.

## Outcome semantiği

- Her variant outcome ve MFE/MAE hesabı kendi `signalPrice` ve `signalTimeMs` değerinden yapılır.
- Variant evaluation, legacy + snapshot evaluation sonrasında aynı run-local candle cache içinde çalışır.
- Candidate variant engine'in kendisi ağ isteği yapmaz.

## Değişmeyenler

- LIVE minimum fiyat hareketi `%1.0`.
- Legacy matched results.
- Legacy WATCH/CONFIRMED.
- Legacy score ve shadow score formülleri.
- Opportunity type ve market phase.
- Legacy lifecycle state/history.
- Snapshot outcome ve TP/SL sözleşmeleri.
- Stage 20 quota/admission/parallel profile davranışı.

## Test

- Önceki baseline: 444 test / 444 başarılı.
- Stage 1 sonrası: 465 test / 465 başarılı.
- Yeni Stage 1 testleri: 21 test.
