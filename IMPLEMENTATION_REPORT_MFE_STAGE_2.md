# ParmTrade MFE Stage 2 — Uygulama Raporu

## Kapsam

`02_Asama_Movement_Viability_Analytics.md` sözleşmesine göre Stage 1 candidate
variant lifecycle'ları üzerinde read-only MFE aday-eleme laboratuvarı uygulandı.
Scanner kararı, threshold'lar veya candidate lifecycle üretimi değiştirilmedi.

## Değiştirilen / eklenen kod

### `movement_viability.py` — yeni

Ana fonksiyonlar:

```text
classify_mfe_success()
summarize_variant_records()
build_baseline_lineage()
build_lineage_reports()
build_movement_viability_analysis_from_histories()
build_movement_viability_analysis()
write_movement_viability_artifacts()
run_movement_viability()
```

### `main.py`

Yalnız iki additive entegrasyon vardır:

1. Batch run final artifact'leri yazıldıktan sonra `run_movement_viability(run_dir)`.
2. EVALUATION_ONLY source candidate içeriyorsa candidate evaluation artifact'leri
   yazıldıktan sonra output run üzerinde `run_movement_viability(output_dir)`.

Scanner filtre veya decision koduna dokunulmadı.

### Testler

- Yeni `test_movement_viability.py`.
- Existing artifact-list testleri `movement_viability/` additive klasörünü kabul edecek
  biçimde güncellendi.
- Existing EVALUATION_ONLY candidate testinde Movement Viability completed 4h sayaçları
  ayrıca doğrulandı.

## Metric sözleşmesi

Primary target:

```text
4h MFE >= %1
```

Secondary target:

```text
4h MFE >= %2
4h MFE >= %3
4h MFE >= %5
```

Pending 4h MFE/MAE ana denominator'a katılmaz.

### Failure capture

```text
fullyExcludedBaselineFailures / totalBaselineFailures * 100
```

`RETAINED_DELAYED` failure capture değildir.

### Success sacrifice

```text
fullyExcludedBaselineSuccesses / totalBaselineSuccesses * 100
```

`RETAINED_DELAYED` success sacrifice değildir.

### Candidate efficiency

```text
failureCapturePct - successSacrificePct
```

Yalnız report-only diagnostik metriktir; threshold seçmez.

### Risk

Ayrı raporlanır:

```text
mean/median/worst/p10 MAE
MAE <= -%3 / -%5 / -%10
mean MFE / abs(mean MAE)
median trade-level MFE/MAE ratio
```

## Local day

Bütün günlük robustness hesabı sabit:

```text
Europe/Istanbul
```

üzerinden yapılır.

## Lineage

Her baseline lifecycle ve shadow variant için:

```text
RETAINED_SAME_TIME
RETAINED_DELAYED
FULLY_EXCLUDED
```

üretilir. Aynı baseline altında birden fazla child re-entry varsa earliest child status/delay
karşılaştırma satırını belirler; bütün child ID'leri ve `childLifecycleCount` saklanır.

## Source immutability

Analiz öncesi ve sonrası bütün `candidate_variants/**` dosyaları SHA-256 ile karşılaştırılır.
Mismatch olursa analiz exception ile durur.

## Diagnostic-only gruplar

```text
EMA distance
RVOL
Taker buy 1h
Spot confirmation
Setup type
Opportunity type
Legacy score
4 shadow score
Signal sequence
OI subgroup
```

Bunların hiçbiri yeni filter veya variant oluşturmaz.

## Otomatik threshold seçimi yok

Manifest açıkça:

```text
thresholdSelectionPolicy = NO_AUTOMATIC_SELECTION
comparativeResult = REPORT_ONLY
```

yazar. `BEST_VARIANT` üretilmez.

## Test sonucu

```text
Stage 1A baseline before work: 473 / 473 PASS
Stage 2 specific tests:          27 / 27 PASS
Final full project suite:       500 / 500 PASS
```

## Bilinen sınırlamalar

- Stage 2 yeni candle çekmez; Stage 1/1A evaluated MFE/MAE artifact'lerini analiz eder.
- 4h pending kayıtlar yalnız coverage sayacında görünür.
- Candidate lineage kaydı Stage 1'deki `parentBaselineVariantLifecycleId` doğruluğuna bağlıdır.
- Bu aşama exit stratejisi, dynamic TP veya MFE path zamanı üretmez.
