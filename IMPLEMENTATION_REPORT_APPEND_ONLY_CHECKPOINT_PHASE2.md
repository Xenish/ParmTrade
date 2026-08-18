# Faz 2 — Append-Only Checkpoint ve Lifecycle Normalizasyonu

## Sonuç

Yeni batch run storage sözleşmesi `2.0` olarak uygulanmıştır. Yetkili nokta
kaynağı artık hash-chain korumalı `timeline_journal.jsonl`; payload envanteri
ise append-only `research_payload_store/manifest_journal.jsonl` dosyasıdır.
`timeline.jsonl`, lifecycle, LONG, candidate ve Pareto dosyaları yalnız
kontrollü duruş/finalization sınırında üretilen türetilmiş görünümlerdir.

Production kararları değişmemiştir. Stage 4–6 domain kimlikleri korunmuştur:

- Stage 4: schema `1.0`, engine `1.0-shadow`
- Stage 5: schema `1.4`, engine `1.4-shadow`
- Stage 6: schema `1.1`, engine `1.1-research`
- frozen production config hash: `420ae9c84a71f781fe6b6297d62f0bc4de9d2f47bd9899256288570d9689318b`

## Yetkili journal sözleşmesi

Her timeline envelope'u `sequence`, `effectiveTimeUtc`, `attempt`,
`recordStatus`, scanner-only `record`, `previousEntrySha256` ve
`entrySha256` taşır. Append işlemi file lock altında tek write + flush/fsync ile
yapılır. `entrySha256`, kendi alanı hariç canonical envelope üzerinden
hesaplanır.

- `COMPLETED` point supersede edilemez.
- Yalnız `FAILED` point artan attempt ile retry edilebilir.
- Reader her effective time için son geçerli attempt'i seçer.
- Yalnız eksik son satır `.recovery/` altına karantinaya alınabilir.
- İç satır, sequence, hash-chain veya payload ref bozukluğu fail-closed olur.
- Metrics ayrı append-only dosyada timeline entry SHA ile bağlanır; eksik
  metrics point'i yeniden koşturmaz ve `PARTIAL_METRICS` üretir.

## Tek nokta checkpoint'i

Point başına kalıcı sıra scanner payload blobları → timeline journal → değişen
snapshot/TP-SL/post-entry state → tek manifest delta → checkpoint metrics → tek
progress update şeklindedir. Her point manifest delta'sı ilgili
`timelineEntrySha256` değerini taşır. Başlangıç ve finalization manifest
delta'ları `checkpoint=null` ile point delta'larından ayrılır.

Lifecycle/candidate/Pareto/summary/metadata full-file writer'ları point loop'unda
çağrılmaz. Writer-spy regresyonu 25/385 sentetik lineerlik testiyle birlikte bu
sınırı kilitler.

## Payload manifest journal

Bağımsız `ResearchPayloadStore` örnekleri aynı process/file lock altında diskten
reload+merge yapar. Delta; yeni/değişen blobIndex kayıtları ve dedup sayaçlarını
taşır. Böylece eski in-memory manifest yeni bir writer'ın blob kayıtlarını
silemez. Resume journal replay ile inventory'yi kurar; durable ref/blob olup
delta eksikse doğrulanmış inventory repair edilir. Bütün-run byte taraması ve
`sizeProjection` yalnız materialization sınırında hesaplanır.

Cache hit sırasında ref'in `rawBytes` ve `compressedBytes` alanları durable blob
metadata'sıyla tekrar doğrulanır; aynı SHA kullanan bozuk ikinci ref cache'ten
geçemez.

## Lifecycle normalizasyonu

Schema 2.0 lifecycle kayıtları inline `initialSnapshot` taşımaz:

- `initialSnapshotCoreRef`
- `initialSnapshotPayloadRefs`
- `initialSnapshotOverlay`

Canonical, LONG, candidate ve Pareto aileleri aynı immutable core'u SHA ile
paylaşır. Adapter; `CORE`, `CORE_WITH_REFS` ve `FULL` logical görünümlerini
record bazında üretir. Inline + normalized karışımı ve core/ref/overlay alan
çakışması fail-closed olur.

`PRE_ENTRY_MARKET_CONTEXT`, core veya ağır payload ref resolver'ını çağırmadan
yalnız allowlisted overlay alanlarını günceller. Ref SHA'ları enrichment boyunca
değişmez.

## Resume, evaluation ve RAM sınırı

Resume yetkili journal'ı compact/ref formunda replay eder; geçmiş noktalar için
ağ isteği yapmaz. Boundary export'ları ve EVALUATION_ONLY lifecycle tüketimi
record/subtree bazında materialize edilir. Phase 1 manifest-only run'lar resume
ve EVALUATION_ONLY kaynağı olarak açık hata ile reddedilir; migration veya
legacy fallback yoktur. Phase 1 ZIP'i yalnız tarihsel attestation kanıtıdır.

## Test kanıtı

Regresyon kapsamı şunları içerir:

- byte-stable journal prefix, retry/duplicate ve tail recovery;
- timeline/manifest internal corruption ve eksik blob fail-closed;
- point başına tam bir timeline ve bir SHA-linked manifest satırı;
- metrics eksikken `PARTIAL_METRICS` ve point'in tekrar çalışmaması;
- 25/385 point lineer büyüme ve per-point full-view writer yokluğu;
- 10. point interruption/resume ile kesintisiz run'ın timeline, canonical,
  LONG, candidate, Pareto, snapshot ve TP/SL logical eşitliği;
- normalized core dedup ve FULL hydration semantic parity;
- PRE_ENTRY sırasında sıfır core/heavy resolver çağrısı;
- multi-writer manifest lost-update ve cache-hit metadata hardening;
- Phase 1 runtime compatibility reddi;
- gerçek 25 point flags-on FULL_RUN interruption/resume + PRE_ENTRY + Stage 4–6.

Makinece okunur nihai ölçümler ve dosya SHA'ları
`APPEND_ONLY_CHECKPOINT_PHASE2_RELEASE_MANIFEST.json` içinde dondurulmuştur.

## Gerçek 25 nokta kabul sonucu

`APPEND_ONLY_PHASE2_FULL_STAGE_25_V1` veri kümesi 4 Ağustos 2026 18:00 UTC
ile 5 Ağustos 2026 00:00 UTC arasında, 15 dakikalık 25 evaluation point ile
`FULL_RUN` olarak çalıştırılmıştır. Beş market-structure research flag'i açıktır.
İlk process tam 10 durable point sonrasında kontrollü olarak durdurulmuş, aynı
run üç resume ile tamamlanmıştır. Timeline journal'da 25 `COMPLETED` envelope,
25 SHA-linked manifest checkpoint'i ve 25 checkpoint metrics kaydı vardır;
retry attempt sayısı sıfırdır.

Finalization sonucu:

- PRE_ENTRY: `COMPLETED`, 25 compressed point chunk ve 13.250 logical panel row;
- Stage 4: 255 feature row ve 231 raw market-structure row;
- Stage 5: 255 derived row;
- Stage 6: 255 label row;
- normalized lifecycle: 103 record, 103 core-ref occurrence, 46 unique core blob
  ve 57 dedup occurrence.

Ölçülen compact run boyutu 44.869.281 byte, streamed inline eşdeğeri
948.725.796 byte ve küçülme oranı `%95,2706` olmuştur. Aynı lineer modelle 385
point projeksiyonu 690.986.927 byte (`0,6435 GiB`) olup 1 GiB kabul sınırının
altındadır. Stage 4 feature/derived artifact sıkıştırması yapılmamıştır; disk
sınırını aşan PRE_ENTRY `market_panel.jsonl`, effective-time başına bir
content-addressed zstd chunk olacak şekilde referanslanmıştır.

Frozen acceptance arşivi
`fixtures/append_only_phase2_full_stage_v1.zip`, SHA-256
`a50f32168b9a0e2d26af2e42423dcafe141d8e012751e31cc921f650cc553468`
değerine sahiptir. `test_append_only_checkpoint_phase2_release.py` arşivdeki
861 attested dosyanın hash'ini, journal replay'i, bütün payload ref'lerini,
normalize lifecycle hydration'ını, PRE_ENTRY chunk'larını, Stage 4–6
validator'larını ve deterministik archive reproducer'ını otomatik doğrular.

## Kapsam dışı

Stage 4 feature/derived JSONL dosyalarının kolonlu veya dosya-seviyesi
sıkıştırılması Faz 3'e bırakılmıştır. Phase 1 migration aracı yoktur.
