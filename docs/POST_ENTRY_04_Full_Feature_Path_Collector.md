# Post-Entry Stage 4 — Full Feature Path Collector

## Amaç

Stage 4, Stage 3 scheduler tarafından üretilen MAIN LONG lifecycle snapshot yükümlülüklerini gerçek current-time market observation'larına dönüştürür. Bir lifecycle için T0, T+15, ... T+240 olmak üzere 17 feature row üretilebilir.

Bu aşama yalnız research collection katmanıdır. Legacy LONG eligibility, WATCH/CONFIRMED, score, opportunityType, marketPhase lifecycle semantics, candidate variants, MFE/MAE ve TP/SL kararları değiştirilmez.

## Historical batch faz ayrımı

Historical batch iki fazdır:

1. Legacy scan/evaluation tamamen tamamlanır; mevcut artifacts ve quota/profile summary yazılır.
2. Ayrı `POST_ENTRY_COLLECTION` request scope içinde post-entry collection pass çalışır.

Böylece research HTTP istekleri legacy scan point timing, retry/profile transitions veya legacy request metrics içine karışmaz.

## Farklı sembollerde paralel fetch

Stage 4, operasyonel `postEntryWorkers` ayarıyla farklı sembollerin observation
fetch işlemlerini paralel çalıştırabilir. `1` sequential/debug referansıdır; runtime
üst sınırı `4` worker'dır.

Paralellik yalnız acquisition sınırındadır:

- aynı sembolden aynı anda en fazla bir fetch çalışır;
- aynı sembolün snapshot zamanları kronolojik fetch edilir;
- tamamlanan observation tamponu `2 × worker` ile sınırlıdır;
- sonuçlar completion sırasından bağımsız olarak `analysisTimeMs → symbol → lifecycleId`
  sırasıyla commit edilir;
- raw MarketStructure, feature JSONL, tracker ACK, state ve progress yazımları yalnız
  ana thread'de yapılır.

Worker hatası veya `QuotaEmergencyError`, başlamamış işleri iptal eder. Commit edilmiş
prefix durable kalır; fetch edilmiş fakat commit edilmemiş observation ACK edilmez ve
resume sırasında yeniden üretilir. Ortak cooperative-cancellation token'ı aktif
worker'ların mevcut HTTP çağrısından sonra yeni endpoint isteği başlatmasını engeller;
kök hata (özellikle HTTP 418 quota emergency) korunarak ana thread'e yükseltilir.

Stage 4 ayrı bir fixed research limiter kullanır. Limiter scanner metriklerini mutate
etmez, fakat aynı IP'nin canlı funding/OI rolling penceresini seed olarak devralır.
General Futures request-weight limiti scanner telemetry `OFF` olsa bile catalog
`exchangeInfo` yanıtından aktarılır. Kesinti/resume sırasında önceki research
request-family sayaçları ve telemetry aggregate'leri kümülatif restore edilir; tam
`resumeState` canlı reported-weight ile funding/OI rolling pencerelerini korur.
Önceki research artifact scanner seed'ini zaten içerdiğinden resume sırasında aynı
scanner seed ikinci kez uygulanmaz.
Research-only latency, utilization, safety ve request-family özeti
`post_entry_api_quota_summary.json` artifact'ına yazılır. Fallback MarketStructure
history pagination çağrıları ayrı request family olarak sayılır. Micro-reversal bu
scheduler'ın dışında kalır.

Quota artifact yalnız pass sonunda yazılmaz: collector başlangıcı, tamamlanmış fetch
ve her durable feature/state commit noktasında `checkpointKind=IN_PROGRESS` olarak
atomik checkpoint edilir; scope normal veya kontrollü hata ile kapandığında
`checkpointKind=FINAL` olur. Böylece process crash sonrasında son durable prefix'in
request sayaçları ve canlı kota state'i resume seed'i olarak kullanılabilir.

Collection summary/progress sayaçları invocation-local değildir. Resume sırasında
mevcut feature artifact'ındaki benzersiz `(symbol, analysisTimeMs)` gruplarından ve
durable snapshot kimliklerinden yeniden kurulur; kesintili ve kesintisiz çalışmanın
summary/progress çıktıları aynı kalır.

`KeyboardInterrupt` başlamamış future'ları iptal eder ve executor'ın aktif HTTP
future'larını beklemeden kontrolü ana thread'e döndürür. Aktif request mevcut timeout
içinde sonlanır; ortak cancellation token bu worker'ın yeni request başlatmasını
engeller. Quota emergency gibi kontrollü worker hatalarında telemetry kapanışının
tutarlı kalması için cooperative drain beklenir.

## Observation source priority

Her `(symbol, analysisTimeMs)` için:

1. `TIMELINE_REUSE`: exact legacy matched result varsa projection yapılır ve yeni market request yapılmaz.
2. `POINT_IN_TIME_FETCH`: timeline'da matched result yoksa Stage-2 filter-neutral hesap katmanı kullanılarak exact historical point observation üretilir.

Forward-fill yoktur.

### T0 notu

Legacy timeline eski contract'ta son 15m mumun tam OHLCV'sini persist etmiyordu. Bu nedenle T0 timeline reuse sırasında ekstra API çağrısı yapmadan mevcut değerler korunur, eksik `open/high/volume/quoteVolume` alanları `None` olur ve row açık biçimde `PARTIAL` + `LATEST_CLOSED_15M_BAR_PARTIAL` olarak işaretlenir. Fake değer üretilmez.

## Point-in-time acquisition

`main.build_post_entry_point_in_time_observation()`:

- exact `analysisTimeMs` cutoff kullanır,
- 15m ve 1h history'yi birer kez alır,
- bütün kullanılan candle'larda `closeTime < analysisTimeMs` şartını korur,
- Stage-2 price/RVOL/hourly/order-flow hesaplarını gate uygulamadan kullanır,
- OI, funding ve spot observation'larını current-time-safe biçimde ekler,
- aynı 15m/1h history çiftini MarketStructure V1.1 için tekrar kullanır.

Price < %1, RVOL düşük veya normalized move düşük olsa bile feature row üretilmesi mümkündür.

## OI research semantics

OI change yalnız:

- yeterli sample,
- 55–65 dakika window,
- `openInterestLatestTimestamp <= openInterestCutoffTime <= analysisTimeMs`

şartlarında kullanılabilir. Aksi halde `openInterestChange1hPct=None`, `oiChangeAvailable=False` ve snapshot `PARTIAL` olur. Raw diagnostic metadata korunur.

## Spot semantics

- `NO_SPOT_PAIR` → `NOT_APPLICABLE`; tek başına data failure değildir.
- Spot pair var fakat veri alınamıyor/zaman hizası bozuk → `PARTIAL`.

## Funding limitation

Mevcut historical funding helper snapshot cutoff'una kadar olan endpoint verisini kullanır fakat final normalized feature contract'a explicit funding observation timestamp taşımamaktadır. Stage 4 gelecekteki funding değerini istemez ve mevcut point-in-time helper semantiğini korur; yine de explicit `fundingTimestamp` doğrulaması için veri sözleşmesi ileride genişletilebilir.

## MarketStructure

- Engine V1.1 matematiği değişmez.
- Point fetch'te `analysisTime=T` ile aynı closed 15m/1h history kullanılır.
- Full raw MarketStructure feature row içine gömülmez.
- Raw record `post_entry_market_structure_raw.jsonl` içinde `(configHash, symbol, analysisTimeMs)` referansıyla dedupe edilir.
- Feature row yalnız compact S/R/FVG summary + `marketStructureRef` taşır.

Ref formatı:

`MS:{marketStructureConfigHash}:{symbol}:{analysisTimeMs}`

## Artifacts

Run klasörüne:

- `post_entry_feature_path.jsonl`
- `post_entry_market_structure_raw.jsonl`
- `post_entry_collection_progress.json`
- `post_entry_collection_summary.json`
- Stage 3'ten `post_entry_tracker_state.json`

üretilir.

### Feature row

Her row lifecycle-specific identity taşır:

- `pathSnapshotId`
- `lifecycleId`
- `symbol`
- `sourceDirection`
- `entryTimeMs`, `entryPrice`
- `analysisTimeMs`
- `minutesSinceEntry`, `barsSinceEntry`, `isEntrySnapshot`
- `observationSource`
- `latestClosed15mBar`
- `features`
- `thresholdMembership`
- `scannerEligibilityAtTime`
- `marketStructureSummary`, `marketStructureRef`
- quality fields

## Threshold membership / scanner eligibility

Her snapshot descriptive olarak `%1 / %1.5 / %2` membership ve legacy common-gate context taşır. Bunlar yeni lifecycle, WATCH/CONFIRMED veya trading side-effect üretmez.

## Quality contract

Row `COMPLETE` yalnız:

- Stage-2 FeatureSnapshotCore COMPLETE,
- latest closed 15m OHLCV tam,
- MarketStructure AVAILABLE

ise mümkündür.

Eksik family olduğunda row `PARTIAL` olur ve `qualityReasons`/`qualityByFamily` bunu açıkça gösterir. PARTIAL row yine durable observation sayılır ve yazıldıktan sonra ACK edilebilir.

## Future safety

Tüm row recursive guard'dan geçer. Future/outcome/MFE/MAE/giveback/TP-SL result aileleri yasaktır. Token-aware guard meşru Binance Futures isimlerini ayırır:

- `futureLongMfe` → reject
- `futureReturnPct` → reject
- `futuresRvol` → allow
- `futuresVolume` → allow

Stage 4 running state veya future label üretmez.

## Transaction order ve crash recovery

Başarılı snapshot için sıra:

1. observation acquire/reuse
2. validate
3. raw MarketStructure durable append-if-absent + fsync
4. feature row durable append-if-absent + fsync
5. tracker ACK
6. tracker state atomic save

Feature row mevcut ama tracker pending ise bu beklenen crash window'dur: resume row'u doğrular, duplicate yazmaz, ACK eder ve state'i kaydeder.

Tracker completed fakat feature row eksikse hard integrity error'dır.

Aynı ID/ref + aynı payload idempotent; aynı identity + farklı payload hard conflict'tir. Bozuk JSONL sessiz skip edilmez.

## Same-symbol/time dedupe

Scheduler obligation'ları `(symbol, analysisTimeMs)` ile gruplanır. Aynı coin/zamanda iki farklı lifecycle varsa observation ve raw MarketStructure bir kez acquire/write edilir; lifecycle-specific iki feature row üretilir.

## Tail replay

Legacy universe scan bittikten sonra scheduler'ın gerekli tail end'i kadar yalnız tracked obligations işlenir. Tail sırasında:

- universe scanner çalışmaz,
- yeni lifecycle kayıt edilmez,
- yalnız due symbol/time çiftleri acquire edilir.

`collection_as_of_ms` henüz tracker tail sonuna ulaşmadıysa unresolved obligations ACTIVE kalır; future market data çekilmez.

## Request accounting

Research request'leri ayrı `POST_ENTRY_COLLECTION` request scope'unda ölçülür ve summary'de `postEntry*` sayaçlarıyla raporlanır. MarketStructure 15m/1h history'yi acquisition ile paylaştığı için ayrıca ikinci history fetch çifti oluşturmaz.

## Point-fetch market phase notu

`marketPhase` stateful lifecycle/hysteresis bilgisidir. Stage 4 point-in-time acquisition stateless olduğu için `marketPhaseCandidate` contemporaneous olarak hesaplanabilir fakat kabul edilmiş `marketPhase` yeniden inşa edilmez (`None` + quality reason). Timeline reuse varsa legacy accepted phase korunur. Stateful temporal phase evolution Stage 5 path analizinde ele alınabilir.

## Bu aşamada olmayanlar

- running MFE/MAE
- running peak / giveback
- temporal deltas / score slope
- future LONG/SHORT labels
- dynamic TP/SL
- trailing stop
- LONG exit / SHORT flip
- yeni score veya S/R/FVG qualification

## Stage 4 v1.1 / Stage 4A artifact-boundary hardening

Stage 5 artifact'i doğrudan okuyacağı için JSON parse edilebilir olması yeterli kabul edilmez. Durable feature row yeniden açıldığında aşağıdaki contract'lar tekrar doğrulanır:

1. `features` içindeki Stage-2 alanlarının tamamı bulunur ve `validate_feature_snapshot_core()` ile yeniden doğrulanır.
2. Lifecycle/snapshot identity Stage-1 builder'larıyla yeniden türetilir; persisted identity birebir eşleşmelidir.
3. `latestClosed15mBar` finite/pozitif OHLC, non-negative volume ve OHLC high/low ilişkilerini sağlamalıdır.
4. Raw MarketStructure içindeki pivot/zone/FVG event timestamp'ları `analysisTimeMs` sonrasına geçemez.

Bu kurallar engine'in doğru üretim yapmasına ek bir **durable artifact corruption defense** katmanıdır.

### Point-fetch marketPhase semantiği

Point-in-time acquisition tek snapshot'a sahiptir ve önceki snapshot/lifecycle hysteresis context'ini bilmez. Bu nedenle her snapshot'ı sahte bir "ilk observation" gibi `IGNITION` yapmak yasaktır.

`POINT_IN_TIME_FETCH`:

```text
marketPhaseCandidate = null
marketPhase = null
phaseConfirmationCount = null
marketPhaseReasonCodes = [MARKET_PHASE_TEMPORAL_CONTEXT_DEFERRED_TO_STAGE5]
```

Timeline reuse varsa legacy scanner'ın o exact time'daki gerçek phase alanları korunur. Stage 5 ordered path üzerinde state machine'i sequential replay edecektir.

### Timeline matched eligibility provenance

Legacy timeline matched result zaten gerçek scanner common gate'lerinden geçmiştir. Eski timeline JSON'da internal-only `oiSampleCount` bulunmaması T0'ı yanlışlıkla OI unusable yapmamalıdır.

Bu nedenle timeline reuse eligibility:

```text
passesPriceGate = true
passesRvolGate = true
passesNormalizedMoveGate = true
oiWindowUsable = true
passesCommonFilters = true
rejectionReasons = []
eligibilityProvenance = LEGACY_MATCHED_RESULT
```

Point fetch descriptive recomputation ise:

```text
eligibilityProvenance = RECOMPUTED_FROM_FEATURE_CORE
```

kullanır.

### missingFeatures provenance

Top-level `missingFeatures` artık:

```text
FeatureSnapshotCore missing
+
observation-level missing
+
Stage-4 artifact-level latestClosed15mBar missing
```

union'ıdır. Böylece T0 PARTIAL satırında eksik OHLCV/internal feature bilgisi yalnız `qualityReasons` içinde değil doğrudan analiz edilebilir missing-data contract'ında da görünür.

---

# Stage 4 v1.2 — Cross-Contract Integrity Hardening

Stage 5 will consume the persisted Full Feature Path as historical truth. Therefore Stage 4 v1.2 adds cross-object consistency checks in addition to the existing per-object validators.

## Raw MarketStructure status and source-time safety

`post_entry_market_structure_raw.jsonl` accepts only:

```text
AVAILABLE
PARTIAL
UNAVAILABLE
```

The recursive temporal guard now includes:

```text
pivot_time_ms
confirmed_at_ms
firstConfirmedAtMs
lastUpdatedAtMs
lastTouchTimeMs
lastBreakTimeMs
lastReclaimTimeMs
createdFromAOpenTimeMs
createdFromBOpenTimeMs
createdFromCOpenTimeMs
availableAtMs
firstMitigationTimeMs
fullyMitigatedAtMs
invalidatedAtMs
```

Every non-null value must be `<= analysisTimeMs`.

## Latest bar ↔ FeatureSnapshotCore single-truth invariant

The compact latest 15m bar and the Stage-2 core describe the same closed candle. Persisted records must satisfy:

```text
bar.openTimeMs  == features.signalCandleOpenTime
bar.closeTimeMs == features.signalCandleCloseTime
bar.open        == features.latestOpen
bar.high        == features.latestHigh
bar.low         == features.latestLow
bar.close       == features.latestClose
bar.close       == features.analysisPrice
bar.close       == features.currentPrice
```

Timeline reuse may contain `None` for fields legacy artifacts never persisted, but both representations must agree about that missingness. `analysisPrice` is the canonical T0 close.

## Threshold membership derivation

`thresholdMembership` is not trusted as an independent stored fact. It is re-derived from `features.priceChange1hPct` during validation and must match exactly.

## Compact MarketStructure ↔ raw artifact reconciliation

When a feature row carries `marketStructureRef`, the referenced raw record is loaded and projected again through `build_post_entry_market_structure_summary(...)`. The rebuilt compact summary must exactly equal the persisted `marketStructureSummary`.

This prevents Stage 5 from reading a compact S/R/FVG state that disagrees with the raw current-time-safe MarketStructure record.

# Stage 4 v1.3 — Eligibility & Chronology Integrity Hardening

Stage 5 will use `scannerEligibilityAtTime` to research which legacy condition deteriorated first after entry. The persisted object is therefore a strict contract rather than an unchecked descriptive dictionary.

## Persisted scanner eligibility invariant

Allowed keys are exactly:

```text
passesPriceGate
passesRvolGate
passesNormalizedMoveGate
oiWindowUsable
passesCommonFilters
rejectionReasons
eligibilityProvenance
```

Allowed provenance:

```text
LEGACY_MATCHED_RESULT
RECOMPUTED_FROM_FEATURE_CORE
```

And:

```text
passesCommonFilters
= passesPriceGate
  AND passesRvolGate
  AND passesNormalizedMoveGate
  AND oiWindowUsable
```

For `LEGACY_MATCHED_RESULT`, all four gates and `passesCommonFilters` must be true and `rejectionReasons` must be empty. Recomputed eligibility additionally validates rejection-reason families against each gate boolean.

## Raw MarketStructure event chronology

Future-cutoff validation remains in force. In addition, persisted event order must be historically possible:

```text
pivot_time_ms <= confirmed_at_ms <= analysisTimeMs
firstConfirmedAtMs <= lastUpdatedAtMs <= analysisTimeMs
createdFromAOpenTimeMs <= createdFromBOpenTimeMs
createdFromBOpenTimeMs <= createdFromCOpenTimeMs
createdFromCOpenTimeMs < availableAtMs <= analysisTimeMs
```

When present, FVG mitigation/invalidation timestamps cannot predate `availableAtMs`; full mitigation cannot predate first mitigation. Zone touch/break/reclaim timestamps cannot predate the zone's first confirmation.

Raw envelope metadata is also typed strictly:

```text
qualityReasons -> list[str]
error          -> str | null
```

## Standalone compact MarketStructure summary

`marketStructureSummary` is now shape-validated even when the raw JSONL is not opened yet. A status-only object such as `{"status": "AVAILABLE"}` is invalid. Both 15m and 1h timeframe summary contracts, including compact nearest-zone/FVG shapes, must be present. Raw-ref reconciliation remains an additional collection/resume integrity check.



# Stage 4D — Frozen Fixture Validation & Semantic Parity

The frozen Stage-4 example fixture is a durable contract fixture, not only a byte snapshot. It must be readable by the current validators before Stage 5 may treat it as historical truth.

Fixture revision:

```text
post-entry-stage4-example-v1.2
```

The T0 timeline-reuse row now explicitly satisfies:

```text
latestClosed15mBar.close
== features.latestClose
== features.analysisPrice
== features.currentPrice

latestClosed15mBar.openTimeMs == features.signalCandleOpenTime
latestClosed15mBar.closeTimeMs == features.signalCandleCloseTime
```

The fixture regression test performs both byte and semantic checks:

```text
all feature rows -> validate_post_entry_feature_record
feature JSONL    -> PostEntryFeatureArtifactStore reopen
all raw MS rows  -> validate_market_structure_raw_record
raw MS JSONL     -> PostEntryMarketStructureArtifactStore reopen
feature ref      -> raw record exists
raw record       -> compact summary rebuild
rebuilt summary  == persisted marketStructureSummary
```

T0 remains PARTIAL because legacy timeline rows do not carry full raw 15m OHLCV. No extra request is issued solely to make the fixture COMPLETE.

Only fixture/test/package data changed in Stage 4D; the Stage 4 v1.3 runtime collector, scanner behavior, MarketStructure mathematics, tracker schedule, tail replay and request ordering remain unchanged.
