# Aşama 15 — Snapshot-Level Outcome

## Eklenenler

- Her completed batch point içindeki matched değerlendirme için deterministik snapshot kaydı.
- `snapshotId = v<modelVersion>-<symbol>-<effectiveTimeMs>` sözleşmesi.
- Snapshot'ın kendi `analysisPrice` değerini kullanan `SNAPSHOT_ANALYSIS_PRICE` referans modeli.
- Ayrı ve atomic `snapshot_outcomes.jsonl` checkpoint artifact'i.
- Ayrı `snapshot_outcome_summary.json` artifact'i.
- Lifecycle ve snapshot outcome sayaçlarının ayrılması.
- `snapshotSequenceInLifecycle`, `lifecycleSnapshotCount`, `tradingDay` ve lifecycle bağlantısı.
- Resume/rebuild deduplication ve değerlendirilmiş outcome alanlarının korunması.
- Aynı sembolün lifecycle ve snapshot outcome kayıtları için run-local mum verisi paylaşımı.
- Single historical run için snapshot outcome artifact'leri.
- Snapshot outcome sürümü ve kurallarının model config/config hash kapsamına alınması.

## Korunan davranışlar

- Legacy score ve scoreBreakdown
- WATCH/CONFIRMED
- Result sıralaması
- Legacy lifecycle event kuralları
- Lifecycle outcome sözleşmesi
- Aşama 9 request benchmark
- Aşama 10 metadata/config hash altyapısı
- Aşama 11 breakout tracking
- Aşama 12 shadow skorlar
- Aşama 13 opportunity type
- Aşama 14 market phase

## Artifact'ler

Batch ve single historical run klasörlerine:

- `snapshot_outcomes.jsonl`
- `snapshot_outcome_summary.json`

Eklenmiştir.
