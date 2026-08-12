# Aşama 12 — Dört Skor Shadow Mode

Bu belge uygulanan Aşama 12 sözleşmesinin proje içi kopyasıdır.

## Karar davranışı

- `score` ve `legacyScore` legacy karar değeridir.
- WATCH/CONFIRMED, sıralama ve lifecycle event kuralları legacy skorla çalışmaya devam eder.
- Yeni skorlar yalnız shadow analiz alanıdır.

## Yeni snapshot alanları

```json
{
  "score": 57,
  "legacyScore": 57,
  "scores": {
    "opportunity": 72,
    "setupQuality": 61,
    "risk": 48,
    "confidence": 83
  },
  "scoreDetails": {},
  "scoreVersion": "2.0-shadow",
  "decisionScoreVersion": "1.x"
}
```

Risk yönü `0 = düşük`, `100 = yüksek` olarak tanımlıdır.

## Lifecycle alanları

```text
initialScores
latestScores
scoreExtremes
shadowScoreVersion
```

PARTIAL snapshot ham shadow skorlarını korur; lifecycle `latestScores` ve extrema değerlerini güncellemez.

## Feature ownership

Primary ownership Aşama 10 sözleşmesini korur. Yalnız aşağıdaki second-order kullanımlar açıkça belgelenmiştir:

- `quoteVolume24h`: opportunity kapasitesi / düşük likidite riski
- `spotConfirmation`: setup doğrulaması / leverage-only riski
- `positioningScenario`: setup tutarlılığı / pozisyonlanma riski

Confidence yalnız data-quality kaynaklarından hesaplanır. `NO_SPOT_PAIR`, `NOT_APPLICABLE` olarak değerlendirilir ve veri hatası sayılmaz.
