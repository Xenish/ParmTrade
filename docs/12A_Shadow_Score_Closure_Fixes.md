# Aşama 12A — Shadow Score Kapanış Düzeltmeleri

## TIME_MISMATCH

Gerçek analiz sonucu artık:

```text
spotDataAvailable = false
spotDataQuality = UNAVAILABLE
timeAlignmentAvailable = false
dataQuality = PARTIAL
```

üretir. Mevcut test fixture'ında confidence skoru 47'dir ve `timeAlignment`
bileşeni 0 puandır. `NO_SPOT_PAIR` veri ya da zaman hizalama hatası değildir.

## Derived risk feature'ları

Yeni additive/shadow alanlar:

```text
excessVolatilityRisk
buyerAbsorptionRisk
leverageOnlyMove
```

Bu değerler mevcut analiz verilerinden üretilir; yeni API isteği yoktur. Legacy
label ve blocker koşulları aynı ortak boolean değerlerini kullanır.

## Versioned transforms

`calculate_shadow_scores()` mapping ve threshold değerlerini yalnız:

```python
SHADOW_SCORE_TRANSFORMS
```

sözleşmesinden okur. Sözleşme `build_model_config()["shadowScores"]["transforms"]`
içinde yer aldığı için herhangi bir transform değişikliği `configHash` değerini değiştirir.
Decision mode hâlâ `LEGACY` kalır.

## Feature usage bütünlüğü

`shadow_score_feature_usage_report()` şunları zorunlu tutar:

```text
set(feature usage score names) == set(SHADOW_SCORE_NAMES)
set(component weight score names) == set(SHADOW_SCORE_NAMES)
```

Her skor için feature-usage component adları ve weight component adları birebir aynı
olmalıdır.

## Korunanlar

- Legacy score ve scoreBreakdown
- WATCH/CONFIRMED
- Setup type ve sıralama
- Lifecycle event kuralları
- Outcome
- Stage 9 request benchmark
- Stage 10 metadata/config hash temeli
- Stage 11 breakout observation tracking
- PARTIAL lifecycle ve resume/rebuild idempotence
