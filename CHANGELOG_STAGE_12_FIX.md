# Aşama 12 — Shadow Score Contract Fixes

## Kapsam

Bu düzeltme yalnız Aşama 12 dört skor shadow-mode uygulamasını tamamlar. Opportunity type, market phase veya V2 karar motoru eklenmemiştir.

## Değişiklikler

### TIME_MISMATCH

- `timeAlignmentAvailable`, `spot_status != "TIME_MISMATCH"` politikasıyla üretiliyor.
- TIME_MISMATCH sonucunda:
  - `spotDataAvailable = false`
  - `spotDataQuality = "UNAVAILABLE"`
  - `timeAlignmentAvailable = false`
  - `dataQuality = "PARTIAL"`
- Mevcut confidence ağırlıklarıyla regression fixture sonucu 47'dir.
- `NO_SPOT_PAIR`, veri veya zaman hizalama hatası sayılmaz.

### Derived risk feature'ları

Yeni additive alanlar:

- `excessVolatilityRisk`
- `buyerAbsorptionRisk`
- `leverageOnlyMove`

Bu alanlar mevcut analiz verilerinden üretilir; yeni API isteği yapılmaz. Legacy label/blocker koşulları ve shadow risk skoru aynı boolean değerleri kullanır.

### Versioned transform sözleşmesi

Bütün shadow mapping ve threshold'ları `SHADOW_SCORE_TRANSFORMS` altında toplandı. `build_model_config()["shadowScores"]["transforms"]` içine dahil edildiği için değişiklikler `configHash` değerini değiştirir; `DECISION_MODE` LEGACY kalır.

### Feature usage bütünlüğü

`shadow_score_feature_usage_report()` artık:

- usage score setini,
- component-weight score setini,
- component/feature key eşitliğini,
- feature ownership izinlerini

doğrular. Eksik veya fazla score adı invalid sonuç üretir.

## Korunan davranışlar

- Legacy `score` ve `scoreBreakdown`
- WATCH/CONFIRMED
- Setup type
- Result sıralaması
- Lifecycle event kuralları
- Outcome
- Stage 9 request benchmark
- Stage 10 metadata/config hash ayrımı
- Stage 11 breakout observation tracking
- PARTIAL lifecycle koruması
- Resume/rebuild idempotence
