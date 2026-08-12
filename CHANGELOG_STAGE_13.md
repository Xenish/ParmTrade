# Aşama 13 — Opportunity Type Shadow Sınıflandırması

## Eklenenler

- Pure `classify_opportunity(features)` sınıflandırıcısı.
- Skorlardan bağımsız, yalnız ham/derived piyasa feature'larına dayalı kurallar.
- Versioned `OPPORTUNITY_CLASSIFICATION_RULES` ve deterministik `OPPORTUNITY_TYPE_PRIORITY`.
- Primary türler:
  - `SQUEEZE_SETUP`
  - `SPOT_LED_BREAKOUT`
  - `BREAKOUT_RETEST`
  - `QUALITY_BREAKOUT`
  - `PRE_BREAKOUT_MOMENTUM`
  - `SPECULATIVE_ACCELERATION`
  - `UNCLASSIFIED`
- Additive snapshot alanları:
  - `opportunityType`
  - `opportunityTags`
  - `opportunityReasonCodes`
  - `classificationQuality`
  - `opportunityClassificationVersion`
  - `opportunityTypeChanged`
- Additive lifecycle alanları:
  - `initialOpportunityType`
  - `latestOpportunityType`
  - `latestOpportunityTags`
  - `latestOpportunityReasonCodes`
  - `opportunityTypeHistory`
- PARTIAL snapshot'ta güvenilir lifecycle type'ını koruma ve ham sınıflandırmayı `rawEvaluation` içinde saklama.
- Eski history kayıtları için güvenli additive migration.
- Model metadata/config hash kapsamına opportunity classification version/rules eklendi.

## Korunan davranışlar

- Legacy `score` ve `scoreBreakdown`
- WATCH/CONFIRMED
- Setup type
- Result sıralaması
- UPDATED/UPGRADED/DOWNGRADED/UNCHANGED kuralları
- Outcome hesapları
- Stage 9 request benchmark
- Stage 10 metadata/config hash altyapısı
- Stage 11 breakout tracking ve observation cursor
- Stage 12 dört skor shadow mode
- Resume/rebuild idempotence

## Not

Opportunity type değişimi bu aşamada legacy lifecycle event üretmez ve hiçbir karar kuralını etkilemez.
