# Aşama 17 — Backtest Analiz Laboratuvarı

## Amaç

Lifecycle, snapshot ve TP/SL verilerini karıştırmadan analiz eden bağımsız bir laboratuvar oluşturmak.

Laboratuvar eşik değiştirmemeli; yalnız rapor üretmelidir.

## Mimari

Scanner dosyasını daha fazla büyütmemek için öneri:

```text
backtest_lab.py
```

Ana CLI import edebilir.

Örnek:

```bash
python main.py --analyze-run backtest_runs/<run-id>
```

veya:

```bash
python backtest_lab.py --run backtest_runs/<run-id>
```

## 1. Üç ayrı analiz evreni

### Lifecycle

```text
Bir fırsat bir kez sayılır.
```

### Snapshot

```text
Her değerlendirme anı ayrı sayılır.
```

### TP/SL

```text
Her entry model + scenario + ambiguity policy ayrı simülasyondur.
```

## 2. Snapshot bağımlılığı

Raw snapshot raporuna ek olarak lifecycle-weighted rapor üret:

```python
snapshotWeight = 1 / lifecycleSnapshotCount
```

En az şu sayaçları birlikte göster:

```text
snapshotCount
uniqueLifecycleCount
uniqueSymbolCount
uniqueTradingDayCount
```

Snapshot count tek başına örnek sayısı gibi sunulmamalı.

## 3. Gruplama boyutları

```text
Opportunity score bucket
Setup quality bucket
Risk bucket
Confidence bucket
Opportunity type
Opportunity tags
Market phase
Setup type
Initial breakout status
Latest breakout status
Signal event
Entry model
TP/SL scenario
Saat
Sembol
Trading day
İlk sinyal / tekrar snapshot
```

## 4. Temel metrikler

```text
N
Weighted N
Unique lifecycle
Unique symbol
Unique day
Positive rate
Weighted positive rate
Average
Median
Trimmed mean
Profit factor
MFE
MAE
Best symbol contribution
Top 3 symbol contribution
Repeated symbol ratio
Ambiguous TP/SL ratio
Data unavailable ratio
```

Profit factor için sıfır-loss durumu açık ele alınmalı.

## 5. Konsantrasyon

Tek sembolün sonucu taşımasını görünür yap:

```text
bestSymbolContributionPct
top3SymbolContributionPct
maxLifecycleContributionPct
```

## 6. Sample size uyarısı

```text
N < 10        → VERY_LOW
10–29         → LOW
30–99         → MEDIUM
N >= 100      → MORE_MEANINGFUL
```

Ayrıca unique lifecycle/day sayısı düşükse ayrı uyarı.

## 7. Development / validation / holdout

Chronological split destekle:

```text
DEVELOPMENT
VALIDATION
HOLDOUT
```

Varsayılan oran config ile:

```text
60 / 20 / 20
```

Aynı trading day iki split'e bölünmemeli.

Holdout raporlanabilir fakat laboratuvar öneri üretirken holdout'a göre eşik optimize etmemeli.

## 8. Version isolation

Farklı:

```text
schemaVersion
modelVersion
scoreVersion
configHash
entryModelVersion
costModelVersion
```

aynı aggregate'e sessizce karıştırılmamalı.

Ya ayrı grup yap ya da açık hata ver.

## 9. Artifact çıktıları

```text
analysis_lab/manifest.json
analysis_lab/lifecycle_summary.json
analysis_lab/snapshot_summary.json
analysis_lab/snapshot_weighted_summary.json
analysis_lab/tp_sl_summary.json
analysis_lab/concentration_report.json
analysis_lab/sample_quality_report.json
```

CSV opsiyonel eklenebilir.

## 10. Testler

En az:

1. Lifecycle bir kez sayılır.
2. Snapshot raw count doğru.
3. Snapshot weighted toplamı lifecycle sayısına eşittir.
4. Unique symbol/day sayaçları doğru.
5. Median/trimmed mean doğru.
6. Profit factor doğru.
7. Zero-loss profit factor politikası doğru.
8. Symbol concentration doğru.
9. Top-3 contribution doğru.
10. Sample warning doğru.
11. Day-based split overlap üretmez.
12. Holdout optimize edilmez.
13. Farklı configHash karıştırılmaz.
14. Lifecycle/snapshot/TP-SL sonuçları ayrıdır.
15. Laboratuvar scanner artifact'lerini değiştirmez.
16. Tüm testler geçer.

## Kabul kriteri

Laboratuvar açıklayıcı ve tekrar üretilebilir rapor üretmeli; otomatik eşik veya kod değişikliği yapmamalıdır.

---

# Aşama 17 kapanış sözleşmesi

Aşama kapanışında aşağıdaki ek kurallar uygulanmıştır:

- Lifecycle-weighted raporda average, median, trimmed mean, profit factor ve MFE/MAE gerçekten ağırlıklıdır.
- Record ve evaluated nüfus sayaçları ayrıdır.
- TP/SL stratejileri `entryModel|scenarioId|ambiguityPolicy` exact key ile ayrı raporlanır.
- Karışık TP/SL overall aggregate yalnız açıklayıcıdır.
- Version guard kayıt sözleşmelerini run metadata ile karşılaştırır.
- Snapshot prediction ve effective lifecycle state dört ayrı gruplama boyutudur.
- Konsantrasyon pozitif net sembol/lifecycle katkısı üzerinden hesaplanır.
- Custom split oranları deterministic largest-remainder yöntemiyle uygulanır.
- Incomplete run analizi `--allow-incomplete` gerektirir.
- `latestBreakoutStatus` look-ahead-sensitive ve descriptive-only olarak işaretlenir.

Bu kapanış kuralları scanner, outcome veya TP/SL motorunu değiştirmez.
