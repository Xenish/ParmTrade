# Aşama 15B — Snapshot Run Contract Version Koruması

## Run-local sürüm

Batch run başında tek bir snapshot contract sürümü seçilir:

- Yeni run: `1.1`
- Eski v1.0 run resume: `1.0`

Aynı run içinde farklı snapshot contract sürümleri karıştırılmaz.

## Bellek ve disk ayrımı

V1.0 kayıtlar okuma sırasında bellekte yeni prediction/lifecycle görünümüne normalize edilebilir. Bu normalizasyon disk migration değildir.

Disk serialization:

- `1.0`: eski state-mixed artifact sözleşmesi
- `1.1`: `prediction`, `lifecycleContext` ve raw-model-input-only `features`

## Checkpoint guard

Yazma öncesi şu üç değer eşit olmalıdır:

```text
record.snapshotOutcomeVersion
record.modelMetadataRef.snapshotOutcomeVersion
run_metadata.modelMetadata.snapshotOutcomeVersion
```

Uyumsuzlukta dosya yazılmaz ve açık hata üretilir.

## No-op resume

Resume sırasında yeni/retry point veya outcome state değişikliği yoksa `snapshot_outcomes.jsonl` yeniden yazılmaz. Böylece v1.0 kaynak dosyanın byte içeriği korunur.
