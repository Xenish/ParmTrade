# MFE Stage 1A — EVALUATION_ONLY Candidate Variant Entegrasyonu

## Problem

MFE Stage 1 FULL_RUN akışında candidate variant lifecycle outcome ve excursion'ları
değerlendiriliyordu. Stage 20 `EVALUATION_ONLY` ise source SCAN_ONLY run içindeki
`candidate_variants/` artifact'lerini yüklemediği için `%1.0/%1.5/%2.0` lifecycle'ların
4h outcome ve MFE/MAE alanları `PENDING` kalıyordu.

## Düzeltme

- `run_evaluation_only_benchmark()` source run'da candidate manifest varsa üç variant
  lifecycle history'yi ayrı record set olarak yükler.
- Candidate record'lar yalnız outcome/excursion evaluation kontratı açısından resetlenir.
  Aşağıdaki alanlar korunur:
  - `signalId`
  - `signalPrice`
  - `signalTimeMs`
  - `parentBaselineVariantLifecycleId`
  - `entryDelayFromBaselineMinutes`
  - `baselineLineageStatus`
  - `initialSnapshot`
- Legacy lifecycle + snapshot + candidate variant outcome değerlendirmesi aynı
  `evaluation_candle_cache_scope()` içinde çalışır.
- Candidate variant girişleri snapshot evreninin subset'i olduğundan mevcut candle cache
  yeniden kullanılır; regression fixture'da candidate var/yok run'ların outcome HTTP fetch
  sayısı eşittir.
- EVALUATION_ONLY output'a additive candidate artifact ağacı eklenir:

```text
candidate_variants/
├── manifest.json
├── summary.json
├── PRICE_1H_MIN_1_0/
│   └── lifecycle_history.json
├── PRICE_1H_MIN_1_5/
│   └── lifecycle_history.json
└── PRICE_1H_MIN_2_0/
    └── lifecycle_history.json
```

- Source run hash kontrolü artık `candidate_variants/**` dosyalarını da kapsar.
- Source run candidate artifact içermiyorsa eski EVALUATION_ONLY output sözleşmesi korunur;
  candidate metadata/artifact eklenmez.

## Ek regression coverage

- `1.49` → yalnız `%1.0`
- `1.99` → `%1.0 + %1.5`
- `9.00` → üç threshold da eligible
- Variant kendi continuity grace'i sonrasında EXPIRED olabilir.
- Baseline lifecycle devam ederken aynı variant daha sonra yeniden NEW olabilir.
- Yeni variant lifecycle yeni ve farklı `signalId` alır.
- SCAN_ONLY candidate 4h outcome/MFE/MAE PENDING → EVALUATION_ONLY EVALUATED.
- Variant-specific signal price/time/lineage korunur.
- Source artifact tree hash'i değişmez.
- Candidate evaluation legacy lifecycle/snapshot sonucunu değiştirmez.
- Candidate artifact olmayan source run eski davranışı korur.
- Tekrarlanan EVALUATION_ONLY duplicate candidate lifecycle üretmez.

## Değişmeyenler

- Candidate threshold değerleri
- LIVE `%1.0` filtresi
- Legacy score/WATCH/CONFIRMED
- Shadow score'lar
- Opportunity type
- Market phase
- TP/SL mantığı
- Stage 20 quota/admission/parallel profile davranışı
