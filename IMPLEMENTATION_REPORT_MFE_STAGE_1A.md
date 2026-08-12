# ParmTrade MFE Stage 1A — Uygulama Raporu

## Kapsam

Stage 1 ana uygulaması korunarak yalnız Stage 20 `EVALUATION_ONLY` eksik candidate variant
entegrasyonu tamamlandı.

## Değiştirilen kod

### `candidate_variants.py`

Yeni yardımcılar:

```text
load_candidate_variant_artifacts()
candidate_variant_evaluation_summary()
write_candidate_variant_evaluation_artifacts()
```

Davranış:

- Source run candidate manifest yoksa `None` döner ve eski EVALUATION_ONLY davranışı sürer.
- Manifest varsa declared variant lifecycle history'leri strict biçimde yüklenir.
- Evaluation output candidate summary, source scan summary alanlarını korurken evaluated
  outcome sayaçlarını yeniden hesaplar.
- Evaluation output source run'a hiçbir yazma yapmaz.

### `main.py`

`run_evaluation_only_benchmark()` artık:

1. Legacy lifecycle'ları resetler.
2. Snapshot outcome record'larını resetler.
3. Source candidate variant artifact'lerini varsa yükler.
4. Her variant için ayrı record set kurar:

```text
candidate:PRICE_1H_MIN_1_0
candidate:PRICE_1H_MIN_1_5
candidate:PRICE_1H_MIN_2_0
```

5. TP/SL legacy/snapshot evaluation ve outcome evaluation ile aynı
   `evaluation_candle_cache_scope()` içinde candidate outcome'ları değerlendirir.
6. Candidate evaluation artifact'lerini yalnız source'da candidate varsa output'a yazar.
7. Source artifact immutability hash kapsamına `candidate_variants/**` dosyalarını dahil eder.

## Immutable candidate alanları

`_reset_outcome_record_for_evaluation()` deep-copy üzerinden yalnız outcome/excursion contract'ını
resetlediği için aşağıdaki alanlar birebir korunur:

```text
signalId
signalPrice
signalTimeMs
parentBaselineVariantLifecycleId
entryDelayFromBaselineMinutes
baselineLineageStatus
initialSnapshot
```

Regression testi bu alanların source ve EVALUATION_ONLY output arasında birebir eşitliğini kontrol eder.

## Shared candle cache

Candidate evaluation ayrı network pipeline kurmaz. Legacy/snapshot outcome değerlendirmesinden
sonra aynı `evaluation_candle_cache_scope()` içinde candidate record set'leri değerlendirilir.

Entegrasyon fixture'ında aynı source run'ın candidate artifact'li ve artifactsiz sürümlerinin
`get_outcome_klines_paginated()` çağrı sayısı birebir eşittir. Candidate evaluation ek outcome
HTTP isteği üretmemektedir.

## Source immutability

`_source_artifact_hashes()` artık root artifact'lere ek olarak:

```text
candidate_variants/**/*
```

dosyalarının SHA-256 değerlerini de kapsar. Test ayrıca source tree'nin tüm dosyalarını bağımsız
hash'leyip EVALUATION_ONLY öncesi/sonrası karşılaştırır.

## Backward compatibility

Source run candidate artifact içermiyorsa:

- candidate loader devre dışı kalır,
- output `candidate_variants/` oluşturulmaz,
- candidate-specific metadata alanları eklenmez,
- eski EVALUATION_ONLY davranışı korunur.

## Test sonucu

```text
MFE Stage 1A final suite: 473 / 473 PASS
```

Candidate-specific test modülü:

```text
29 / 29 PASS
```

## Bilerek yapılmayanlar

- Candidate threshold değişikliği
- Threshold winner seçimi
- Legacy filtre/score değişikliği
- Opportunity type değişikliği
- Market phase değişikliği
- Candidate TP/SL universe ekleme
- Dynamic TP/trailing
- MFE viability analizi (Aşama 2)
- MFE path analizi (Aşama 3)
