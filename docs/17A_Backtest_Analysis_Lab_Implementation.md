# Aşama 17 — Backtest Analiz Laboratuvarı Uygulama Notları

## Mimari ve güvenlik sınırı

Laboratuvar `backtest_lab.py` içinde scanner'dan bağımsız ve read-only çalışır.
`main.py` ve `tp_sl.py` import edilmez veya değiştirilmez; tamamlanmış run
artifact'leri doğrudan okunur.

Varsayılan çalışma:

```bash
python3 backtest_lab.py --run backtest_runs/<run-id>
```

Eksik run yalnız açık izinle analiz edilir:

```bash
python3 backtest_lab.py --run backtest_runs/<run-id> --allow-incomplete
```

Laboratuvar source artifact'lerin SHA-256 değerlerini çalışma öncesi ve sonrası
karşılaştırır. Kaynak dosyalardan biri değişirse çalışma hata verir.

## Analiz evrenleri

- Lifecycle: her lifecycle bir kez değerlendirilir.
- Snapshot: her snapshot ayrı gözlemdir.
- Snapshot weighted: her snapshot `1 / lifecycleSnapshotCount` ağırlığı taşır.
- TP/SL lifecycle ve snapshot: ayrı raporlarda tutulur.

Lifecycle, snapshot ve TP/SL sayaçları birbirine karıştırılmaz.

## Weighted snapshot sözleşmesi

Lifecycle-weighted raporda yalnız ortalama değil bütün ana dağılım ölçüleri
ağırlıklıdır:

```text
weightedAverageReturnPct
weightedMedianReturnPct
weightedTrimmedMeanReturnPct
weightedProfitFactor
weightedAverageMfePct
weightedAverageMaePct
```

Backward-compatible alanlar weighted raporda weighted değerleri taşır:

```text
averageReturnPct
medianReturnPct
trimmedMeanReturnPct
profitFactor
averageMfePct
averageMaePct
```

Ham değerler `unweighted*` alanlarında korunur. Weighted sample-size seviyesi raw
snapshot sayısından değil `weightedN` ve evaluated unique lifecycle sayısından
türetilir.

## Record ve evaluated nüfusları

Her özet iki nüfusu ayrı gösterir:

```text
recordCount
recordUniqueLifecycleCount
recordUniqueSymbolCount
recordUniqueTradingDayCount

n
uniqueLifecycleCount
uniqueSymbolCount
uniqueTradingDayCount
```

İlk grup bütün kayıtlardır. İkinci grup yalnız return açısından included/evaluated
kayıtlardır. Sample warning'ler evaluated nüfusa göre hesaplanır.

MFE ve MAE nüfusları ayrıca:

```text
mfeEvaluatedCount
maeEvaluatedCount
```

ile raporlanır.

## TP/SL exact strategy sözleşmesi

Her laboratuvar TP/SL satırı deterministik anahtar taşır:

```text
tpSlStrategyKey = entryModel|scenarioId|ambiguityPolicy
```

`tp_sl_summary.json` içinde lifecycle ve snapshot evrenlerinin her birinde ayrı:

```json
{
  "strategies": {
    "SIGNAL_CLOSE|PCT_1_0_5|CONSERVATIVE": {
      "entryModel": "SIGNAL_CLOSE",
      "scenarioId": "PCT_1_0_5",
      "ambiguityPolicy": "CONSERVATIVE",
      "overall": {},
      "chronologicalSplit": {},
      "groups": {}
    }
  }
}
```

üretilir. Karışık overall aggregate korunur fakat:

```text
MIXED_STRATEGIES_DESCRIPTIVE_ONLY
```

olarak işaretlenir ve strateji karşılaştırmasında kullanılmamalıdır.

## Snapshot prediction ve effective-state boyutları

Snapshot kayıtları şu dört ayrı boyuta açılır:

```text
predictionOpportunityType
effectiveOpportunityType
marketPhaseCandidate
effectiveMarketPhase
```

Backward-compatible alias politikası:

```text
opportunityType → predictionOpportunityType
marketPhase     → effectiveMarketPhase
```

Version 1.0 snapshot'lar için açık fallback politikası manifest içinde yazılır.
Raw prediction ile lifecycle tarafından kabul edilmiş effective state aynı boyutta
karıştırılmaz.

## Konsantrasyon

Sembol ve lifecycle katkısı önce netleştirilir:

```python
net_contribution = sum(returnPct * weight)
```

`bestSymbolContributionPct`, `top3SymbolContributionPct` ve
`maxLifecycleContributionPct` pozitif net katkıların toplamı üzerinden hesaplanır.

Yalnız pozitif satırları kullanan eski görünüm ayrı ve açık alanlarda korunur:

```text
grossPositiveBestSymbolContributionPct
grossPositiveTop3SymbolContributionPct
grossPositiveMaxLifecycleContributionPct
```

## Chronological split

Trading day'ler deterministic largest-remainder allocation ile DEVELOPMENT /
VALIDATION / HOLDOUT'a atanır. Aynı gün parçalanmaz ve oranı sıfır olan split gün
almaz.

Örnek:

```text
10 gün, 0/0/100   → 0/0/10
10 gün, 100/0/0   → 10/0/0
10 gün, 60/20/20  → 6/2/2
```

Rapor şu alanları taşır:

```text
actualDayCounts
splitWarnings
dayAssignment
```

Gün sayısı non-zero split sayısından azsa:

```text
TRADING_DAYS_BELOW_NON_ZERO_SPLIT_COUNT
```

uyarısı üretilir. Threshold optimizasyonu yalnız DEVELOPMENT için izinli olarak
işaretlenir; laboratuvarın kendisi optimizasyon yapmaz.

## Version isolation

Önce `run_metadata.json` üzerinden beklenen run contract oluşturulur:

```text
schemaVersion
modelVersion
scoreVersion
configHash
snapshotOutcomeVersion
tpSlSimulationVersion
entryModelVersion
costModelVersion
```

Kayıtlar:

1. Kendi universe'leri içinde aynı olmalıdır.
2. Run metadata ile eşleşmelidir.
3. Ortak base alanlarda diğer universe'lerle eşleşmelidir.

Aşama 16 metadata'sında `entryModelVersion` ve `costModelVersion` doğrudan yoksa,
`tpSlSimulationVersion = 1.0` için açık ve versioned fallback kullanılır:

```text
entryModelVersion = 1.0
costModelVersion  = NONE
```

Bilinmeyen TP/SL sürümü için sessiz fallback yapılmaz.

## Incomplete run politikası

Manifest şu alanları taşır:

```text
sourceRunStatus
pointCount
processedPointCount
failedPointCount
completionRatioPct
```

Varsayılan olarak yalnız eksiksiz `COMPLETED` run analiz edilir. PARTIAL, FAILED,
INTERRUPTED veya point eksiği bulunan run için `--allow-incomplete` zorunludur.
Bu durumda manifest ve `sample_quality_report.json` içine:

```text
INCOMPLETE_SOURCE_RUN
```

uyarısı yazılır.

## Look-ahead-sensitive boyutlar

Lifecycle final state'i entry sonrasında oluşabileceği için manifest:

```json
{
  "lookaheadSensitiveDimensions": ["latestBreakoutStatus"],
  "lookaheadSensitiveDimensionPolicy": "DESCRIPTIVE_ONLY_NOT_FOR_ENTRY_THRESHOLD_OPTIMIZATION"
}
```

alanlarını taşır.

## Üretilen artifact'ler

```text
analysis_lab/manifest.json
analysis_lab/lifecycle_summary.json
analysis_lab/snapshot_summary.json
analysis_lab/snapshot_weighted_summary.json
analysis_lab/tp_sl_summary.json
analysis_lab/concentration_report.json
analysis_lab/sample_quality_report.json
```
