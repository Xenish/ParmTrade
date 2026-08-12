# Aşama 15 — Snapshot Prediction-State Contract Düzeltmesi

## Değişiklikler

- `SNAPSHOT_OUTCOME_VERSION` `1.1` olarak artırıldı.
- Snapshot kayıtlarına `prediction` ve `lifecycleContext` alanları eklendi.
- Raw prediction ile lifecycle tarafından kabul edilen effective state ayrıldı.
- Top-level compatibility alanlarının kaynak politikası açıkça tanımlandı.
- `features` yalnız ham teknik/model-input alanlarla sınırlandı.
- Version 1.0 snapshot kayıtları için bellekte normalizasyon eklendi.
- Eski snapshot dosyalarının otomatik yeniden yazılması engellendi.
- Snapshot model config ve metadata referansı 1.1 sözleşmesini taşıyor.
- COMPLETE ve PARTIAL source-separation regresyon testleri eklendi.
- Generated run klasörleri ve Python bytecode dosyaları dağıtım paketinden çıkarıldı.
- `SHA256SUMS.txt` yalnız ZIP içindeki gerçek dosyalar için yeniden üretildi.

## Değişmeyen davranışlar

- Snapshot ID ve reference price
- Exact horizon candle seçimi
- LONG/SHORT directional outcome
- MFE/MAE
- Resume/rebuild deduplication
- Timeline immutability
- Lifecycle ve snapshot sayaç ayrımı
- Run-local candle reuse
- Legacy score, status, sort ve lifecycle event kuralları
- Stage 9–14 davranışları
