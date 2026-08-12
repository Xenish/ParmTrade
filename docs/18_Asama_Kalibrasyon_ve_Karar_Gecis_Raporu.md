# Aşama 18 — Kalibrasyon ve Karar Geçiş Raporu

## Önemli

Bu aşama yeterli shadow veri olmadan uygulanmamalıdır.

Minimum öneri:

```text
100+ unique lifecycle
birden fazla trading day
development + validation + untouched holdout
```

Bu aşama production karar motorunu değiştirmez.

## Amaç

Dört skorun gerçekten faydalı olup olmadığını ve V2 karar politikasına geçmenin mantıklı olup olmadığını raporlamak.

## 1. Girdi

Bir veya birden fazla tamamlanmış run:

```bash
python backtest_lab.py --calibrate run1 run2 run3
```

Sürüm uyumluluğu kontrol edilmeli.

## 2. Score kalite analizi

Her skor için:

```text
distribution
missing rate
0/100 saturation
bucket outcome
rank correlation
monotonicity
stability across days
stability across symbols
```

Risk için beklenen ilişki ters yöndedir.

Confidence, outcome olasılığı gibi yorumlanmamalı; veri eksikliği ve tahmin kararlılığı raporlanmalıdır.

## 3. Overlap ve double counting

Feature ve score korelasyonları:

```text
opportunity vs setupQuality
setupQuality vs risk
confidence vs dataQuality
```

Aşırı korelasyon uyarısı üret:

```text
|correlation| > configured threshold
```

Bu otomatik olarak skor silmemeli.

## 4. Legacy karşılaştırması

En az:

```text
Legacy WATCH/CONFIRMED
Shadow V2 policy candidate
```

karşılaştır:

- Signal count
- Unique lifecycle count
- Positive rate
- Median return
- MFE/MAE
- Symbol concentration
- Day stability
- Missed legacy winners
- Removed legacy losers
- New V2 signals

## 5. Candidate policy

Tek toplam skor üretme.

Örnek policy yalnız rapor olarak:

```python
confirmed_v2 = (
    setupQuality >= X
    and confidence >= Y
    and risk <= Z
    and opportunityType in CONFIRMABLE_TYPES
    and not blockers
    and dataQuality == "COMPLETE"
)
```

X/Y/Z yalnız DEVELOPMENT'ta aranabilir.

VALIDATION sonuçları ayrı.

HOLDOUT tek final değerlendirmede kullanılmalı; tekrar threshold aramak için kullanılmamalı.

## 6. Geçiş kapısı

Rapor:

```json
{
  "migrationRecommendation": "DO_NOT_MIGRATE | COLLECT_MORE_DATA | READY_FOR_CONTROLLED_TRIAL",
  "reasons": [],
  "development": {},
  "validation": {},
  "holdout": {},
  "candidatePolicy": {}
}
```

Önerilen minimum kapılar:

- Legacy regression korunuyor.
- Shadow missing oranı kabul edilebilir.
- Score dağılımları çökük değil.
- Validation legacy'den belirgin kötü değil.
- Holdout performansı aşırı bozulmuyor.
- Sembol konsantrasyonu kabul edilebilir.
- Sonuç tek güne bağlı değil.

## 7. Çıktı

```text
calibration_report.json
migration_recommendation.json
score_diagnostics.json
legacy_vs_v2.json
```

## 8. Testler

En az:

1. Development threshold arar.
2. Validation threshold aramaz.
3. Holdout threshold aramaz.
4. Score saturation raporu doğru.
5. Missing rate doğru.
6. Correlation raporu doğru.
7. Legacy/V2 confusion matrix doğru.
8. Symbol/day stability doğru.
9. Yetersiz sample → COLLECT_MORE_DATA.
10. Kötü holdout → DO_NOT_MIGRATE.
11. Rapor production config'i değiştirmez.
12. Tüm testler geçer.

## Kabul kriteri

Aşama yalnız bilimsel geçiş raporu üretmeli; karar motorunu otomatik değiştirmemelidir.

---

## Uygulama kapanış notu — Contract 1.1

Aşama 18 uygulamasında bilimsel sample gate şu üç nüfusu açıkça ayırır:

```text
sourceEvaluatedBySplit
legacySelectedEvaluatedBySplit
v2CandidateEvaluatedBySplit
```

V2 migration yeterliliği yalnız `v2CandidateEvaluatedBySplit` üzerinden ölçülür:

```text
DEVELOPMENT >= 30
VALIDATION  >= 10
HOLDOUT     >= 10
```

DEVELOPMENT'ta bu minimumu sağlayan policy bulunamazsa:

```text
candidatePolicy = null
v2EvaluationStatus = NOT_EVALUATED_NO_DEVELOPMENT_POLICY
```

olur. Fallback policy uygulanmaz ve VALIDATION/HOLDOUT V2 performansı
hesaplanmaz. Sample eksikliği kötü performans olarak değil:

```text
COLLECT_MORE_DATA
```

olarak sınıflandırılır. Production karar modu bu rapor aşamasında her zaman
`LEGACY` kalır.
