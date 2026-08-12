# Aşama 15A — Snapshot Prediction-State Contract Fix

## Sözleşme

Snapshot outcome kaydı üç ayrı veri alanı taşır:

### `features`

Yalnız ham teknik ve model-input feature'ları içerir. Classifier ve state-machine çıktıları burada yer almaz.

### `prediction`

O point'te scanner'ın ham olarak ürettiği ölçüm ve sınıflandırmaları içerir:

- Legacy ve shadow skorlar
- Raw opportunity type, tag ve reason code'lar
- Classification quality
- Raw market phase candidate
- Raw data quality

### `lifecycleContext`

Lifecycle tarafından güvenilir kabul edilen effective durumu içerir:

- Signal event
- Effective opportunity type
- Effective market phase
- Phase confirmation count

## Top-level uyumluluk politikası

- `legacyScore` ve `scores`: raw prediction
- `opportunityType`: raw prediction
- `marketPhaseCandidate`: raw prediction
- `marketPhase`: effective lifecycle phase
- `signalEvent`: lifecycle context

## Version 1.0 uyumluluğu

Version 1.0 kayıtları okunurken `prediction` ve `lifecycleContext` bellekte üretilir. Kaynak dosya değiştirilmez. Eski stateful feature alanları normalize edilmiş `features` sözleşmesinden çıkarılır.
