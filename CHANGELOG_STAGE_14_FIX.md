# Aşama 14 Kapanış Düzeltmesi

## Kapsam

Bu paket yalnız market phase inference katmanındaki iki erişilemeyen geçişi düzeltir:

- `EXHAUSTION -> DECAY`
- `ACCEPTANCE -> EXPANSION`

Snapshot outcome, TP/SL, V2 karar motoru, yeni filtre veya cache eklenmemiştir.

## Değişiklikler

### Exhaustion recovery

- Exhaustion desteği `exhaustion_supported` boolean'ı olarak phase'den bağımsız hesaplanır.
- Yapısal failure her zaman önce değerlendirilir.
- Mevcut phase `EXHAUSTION` iken risk baskısı sürüyorsa phase stabil kalır.
- Risk baskısı soğuduğunda candidate `DECAY` olur.
- `EXHAUSTION -> DECAY` iki ardışık COMPLETE doğrulama istemeye devam eder.
- Reason code'lar:
  - `EXHAUSTION_PRESSURE_COOLING`
  - `EXHAUSTION_RISKS_REDUCED`

### Acceptance re-expansion

- `MARKET_PHASE_INFERENCE_RULES["reExpansion"]` eklendi.
- `ACCEPTANCE -> EXPANSION` yalnız holding korunuyorsa, derived risk yoksa, önceki COMPLETE snapshot'a göre yeterli strengthening ve yeterli absolute expansion kanıtı varsa üretilir.
- Yalnız yüksek absolute değerler stabil acceptance'ı expansion'a döndürmez.
- Geçiş iki ardışık COMPLETE doğrulama ister.
- Reason code policy ayrı versioned constant olarak tutulur.

### Transition erişilebilirliği

Transition haritasındaki bütün 14 edge, `infer_market_phase_candidate()` üzerinden ham feature snapshot'larıyla test edilmektedir.

### PARTIAL

PARTIAL snapshot recovery veya re-expansion candidate'ını raw evaluation içinde gösterebilir; ancak phase, pending candidate/count, latest COMPLETE feature snapshot ve phase history değişmez.

### Versioning

- `MARKET_PHASE_VERSION = 1.0.1-shadow`
- Re-expansion, exhaustion recovery ve reason-code policy model config içine eklenmiştir.
- Bu alanlardaki değişiklikler `configHash` değerini değiştirir.
- `decisionMode = LEGACY` korunur.
