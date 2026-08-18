# Referanslı ve Sıkıştırılmış Backtest Depolaması — Faz 1

## Sonuç

Yeni `BATCH_HISTORICAL` ve `EVALUATION_ONLY` run'ları artık ağır araştırma
payload'larını JSON artifact'lerine tekrar tekrar gömmez. Payload, run-level
content-addressed depoda canonical JSON SHA-256 kimliğiyle bir kez saklanır;
timeline, lifecycle, LONG lifecycle, candidate variant, Pareto, snapshot ve
role-policy artifact'leri yalnız küçük bir referans taşır.

Bu değişiklik yalnız kalıcı temsili değiştirir. Scanner, karar motoru ve
araştırma hesapları tam hydrate edilmiş aynı semantik payload ile çalışır.
Production karar kuralları değiştirilmemiştir.

## Frozen storage sözleşmesi

- Storage schema: `1.0`
- Store implementation: `1.0.1`
- Canonical JSON: UTF-8, sorted keys, compact separators, `allow_nan=false`
- Hash: sıkıştırılmamış canonical JSON üzerinden SHA-256
- Codec: Zstandard `>=0.23,<1`, level 6
- Zstd frame checksum: açık
- Zstd content size: açık
- Process-local LRU: 256 MiB
- Legacy inline run resume/read: desteklenmez
- Aynı run içinde inline/ref karışımı: reddedilir

Depo düzeni:

```text
research_payload_store/
  manifest.json
  blobs/<sha-prefix>/<sha256>.json.zst
```

Ref alanları exact-contract olarak `storageSchemaVersion`, `payloadKind`,
`sha256`, `codec`, `rawBytes`, `compressedBytes` alanlarından oluşur.

## Dayanıklılık ve resume

Blob yazımı canonical encode → compress → geçici dosya → flush/fsync → atomic
replace → decode/size/SHA doğrulama sırasını izler. Aynı SHA thread/process
kilidiyle idempotenttir. Referanssız blob güvenli orphan'dır. Resume başında
`.tmp` dosyaları temizlenir ve run içindeki bütün JSON/JSONL referansları
analiz başlamadan doğrulanır.

Bir run'a bağlanan bağımsız store örnekleri manifest checkpoint'inde kilit
altında disk manifestini yeniden yükleyip union/size/stat merge yapar. Böylece
main ile Stage 4'ün eski in-memory manifest üzerinden birbirinin blobIndex
kayıtlarını silmesi engellenir. LRU hit'inde de ref'in `rawBytes` ve
`compressedBytes` değerleri cached metadata ile yeniden karşılaştırılır;
aynı SHA taşıyan bozuk ikinci ref cache üzerinden kaçamaz.

Eksik blob, yanlış compressed/raw byte sayısı, bozuk Zstd frame, canonical JSON
uyuşmazlığı veya SHA uyuşmazlığı fail-closed hata üretir. Hydrate çağrıları
mutation izolasyonlu deep copy döndürür.

## Artifact sınırları

- `timeline.jsonl`: `marketStructureResearchRef`
- 4 KiB üzerindeki base `marketStructure`, target-aware ve downside-target-aware
  payload'ları da aynı store'da kendi typed ref alanlarıyla externalize edilir;
  bu, lifecycle/candidate/Pareto tekrarlarının toplam run boyutunu sınırlamak
  için storage-only bir genişletmedir
- `lifecycle_history.json` ve `long_lifecycle_history.json`: ref korunur
- snapshot outcomes ve role-policy artifact'leri: ortak compactor
- candidate variant ve Pareto timeline/history: aynı run store'u
- Stage 4 raw: küçük envelope + `dataRef`; inline `data` yok
- Stage 4 feature path: ortak compactor; ağır nested structure yalnız typed ref
- Stage 5: raw index SHA alanı `inputMarketStructureIndexSha256`
- Stage 5 raw view: blobları gerektiğinde açan lazy `Mapping`
- Stage 5 feature view: her compact satır read-only lazy `Mapping`; target-aware
  subtree yalnız alan erişiminde hydrate edilir ve offline resolver hydrated
  değer tutmaz
- Evaluation-only: source store fail-closed doğrulanır; çıktı kendi store'una
  dedup edilir
- Long-lived batch RAM timeline'ı nokta tamamlandıktan sonra ref taşır
- Resume snapshot/TP-SL, final CSV/validation ve evaluation-only rehome yolları
  record/subtree bazında işler; bütün run payload'ını tek seferde hydrate etmez

## Sürüm sınırı

- Stage 4 feature schema/engine: `1.0` / `1.0-shadow` (frozen domain contract; storage is independently versioned)
- Stage 5 schema/engine: `1.4` / `1.4-shadow`
- Stage 6 schema/engine: `1.1` / `1.1-research`

Eski fixture sürümleri yalnız repository içindeki frozen semantic projection
testlerinde kabul edilir. `BATCH_HISTORICAL` production metadata'sı varsa
compact `artifactStorage` zorunludur; legacy fallback yoktur.

## Frozen compact fixture

`fixtures/post_entry_compact_stage456_v1` tamamen offline yeniden üretilebilir
Stage 4–6 fixture'ıdır. Üretici:
`generate_compact_post_entry_fixture.py`.

Fixture 17 feature observation, 16 raw index row ve 16 Zstd blob içerir. Frozen
manifest ölçümü:

- Ham unique payload: 37,728 byte
- Sıkıştırılmış unique payload: 10,980 byte
- Compression ratio: `0.2910`
- 385-point bütün fixture projeksiyonu: yaklaşık `7.49 MB`

Fixture testleri index→ref→blob zincirini, bütün dosya hashlerini, lazy cache
davranışını ve Stage 5/6 current-output validation'ını doğrular.

## Kabul testleri

Automated kabul kapsamı:

- canonical round-trip, key-order hash parity ve cross-kind dedup
- missing/truncated/wrong-size/wrong-SHA fail-closed
- concurrent same-hash write ve orphan/tmp resume
- 256 MiB LRU mutation isolation
- 25-point, altı artifact-family synthetic flags-on ölçümü
- inline taraması ve `%85` minimum küçülme
- 10. noktada kesinti/resume ile kesintisiz artifact/blob byte paritesi
- Stage 4 compact index, duplicate identity ve missing-blob preflight
- Stage 5 lazy hydration ve semantic parity
- Stage 6 current version/label parity
- candidate/Pareto evaluation-only source immutability
- compact-only resume ve legacy rejection

Manifestte gerçek run toplamından `bytesPerObservedPoint`,
`projected385PointBytes` ve `projected385Under1GiB` üretilir. Son projeksiyon,
opsiyonel Stage 4–20 finalization artifact'leri tamamlandıktan sonra yeniden
checkpoint edilir.

## Gerçek 25 nokta flags-on FULL_RUN kabulü

`2026-08-04 18:00–2026-08-05 00:00 UTC`, 15 dakika grid ve beş
MarketStructure research flag'i açık gerçek `FULL_RUN`, tam 10 durable timeline
satırında kontrollü olarak kesilmiş ve aynı klasörden resume edilmiştir. Run
finalization sırasında macOS'un ürettiği bir sync-conflict kopyası fail-closed
kontrolü tetiklemiş; kopya silinmeden recoverable quarantine'a alınmış ve aynı
compact Stage-4 checkpoint'inden ikinci resume ile devam edilmiştir. Nihai
durum 25/25 `COMPLETED`, resume count `2` ve duplicate effective-time yoktur.

Gerçek zincir 255 Stage-4 feature observation, 231 raw MarketStructure index
row, 255 Stage-5 derived row ve 255 Stage-6 label üretmiştir. Frozen archive:
`fixtures/referenced_backtest_full_stage_v1.zip`. Archive; source run
artifact'lerinin tümünü, blob store'u, dosya SHA listesini ve acceptance
attestation'ı içerir. Test manifest sabitlerini okumakla yetinmez: ZIP'i açar,
dosya hashlerini, typed ref/blob zincirini, Stage 4–6 record semantiğini ve
ölçümü yeniden hesaplar.

Inline baseline artık payloadları RAM'e açarak kurulmaz. Exact durable artifact
byte'ları üzerinde ref objesi canonical raw payload boyutuyla streaming olarak
değiştirilir; her unique blob boyut/SHA açısından doğrulanır.

- doğrulanan ref occurrence: `1.436`
- compact run bytes: `41.894.124`
- streamed inline baseline: `775.390.830`
- toplam küçülme: `%94,5970`
- minimum `%85` gate: `PASS`
- 385 nokta projeksiyonu: `645.169.510` byte (`0,601 GiB`)
- `1 GiB` gate: `PASS`
- frozen ZIP: `11.105.105` byte
- ZIP SHA-256: `ee5ba408bc5ba0d68afaa65a21ff7e13676be27a4906cf434545af6b75b9b589`

## Kapsam dışı

Append-only timeline, daha ileri lifecycle normalizasyonu ve ikinci checkpoint
optimizasyonu Faz 2'ye bırakılmıştır. Legacy parser, migration aracı veya
inline fallback eklenmemiştir.
