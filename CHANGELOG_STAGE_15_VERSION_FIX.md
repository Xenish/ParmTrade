# Aşama 15 — Run-Local Snapshot Contract Version Düzeltmesi

## Değişiklikler

- Batch başlangıcında run-local `snapshotOutcomeVersion` çözümleniyor.
- Yeni run'lar `1.1`, eski v1.0 resume run'ları `1.0` kullanıyor.
- Bilinmeyen contract version açık `RuntimeError` üretiyor.
- Snapshot builder ve serializer version-aware hale getirildi.
- V1.0 resume sırasında yeni point kayıtları eski v1.0 disk sözleşmesiyle yazılıyor.
- V1.0 kayıtlar bellekte `prediction` ve `lifecycleContext` alanlarına normalize edilebiliyor; diskte otomatik migration yapılmıyor.
- Resume başlangıcındaki koşulsuz snapshot checkpoint kaldırıldı.
- Snapshot dosyası yalnız snapshot state gerçekten değiştiğinde yeniden yazılıyor.
- Checkpoint öncesi record, metadata ref ve run metadata contract sürümleri doğrulanıyor.
- Snapshot summary run-local contract sürümünü raporluyor.
- Snapshot contract serialization politikası model config ve config hash kapsamına eklendi.

## Korunan davranışlar

- Snapshot ID ve reference price
- Exact horizon candle
- LONG/SHORT outcome
- MFE/MAE
- Timeline immutability
- Duplicate önleme ve run-local candle reuse
- Legacy score, status, sort ve lifecycle
- Stage 9–14 davranışları
