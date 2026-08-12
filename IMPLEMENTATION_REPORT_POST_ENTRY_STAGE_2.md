# IMPLEMENTATION REPORT — Post-Entry Stage 2
## Shared Feature Snapshot Core

## 1. Sonuç

Stage 2 tamamlandı. Production LONG scanner karar davranışı değişmedi. Market feature hesaplama ile legacy candidate kararları ayrıldı ve matched result raw feature alanları `feature_snapshot.py` içindeki shared current-time contract üzerinden akıyor.

Runtime post-entry tracking başlamadı.

## 2. Yeni dosyalar

```text
feature_snapshot.py
fixtures/post_entry_stage2_scanner_parity_v1.json
test_feature_snapshot.py
test_post_entry_stage2.py
docs/POST_ENTRY_02_Shared_Feature_Snapshot_Core.md
CHANGELOG_POST_ENTRY_STAGE_2.md
IMPLEMENTATION_REPORT_POST_ENTRY_STAGE_2.md
TEST_REPORT_POST_ENTRY_STAGE_2.txt
```

## 3. Değişen mevcut dosyalar

```text
main.py
test_post_entry_stage1.py
SHA256SUMS.txt
```

`test_post_entry_stage1.py` değişikliğinin tek nedeni Stage-1'e özgü `main.py` byte freeze assertion'ının Stage-2'nin zorunlu `main.py` refactor'ıyla çelişmesidir. Stage-1 domain package/fixture SHA'ları değişmedi. Eski main SHA Stage-2 parity fixture'da saklanır.

## 4. Shared core public API

```text
FEATURE_SNAPSHOT_CORE_VERSION = 1.0-shadow

build_15m_base_feature_context
build_candle_shape_feature_context
build_breakout_rvol_feature_context
build_hourly_feature_context
build_oi_feature_context
build_feature_snapshot_core
validate_feature_snapshot_core
feature_snapshot_json_contract
feature_snapshot_canonical_hash
find_forbidden_feature_paths
```

## 5. Scanner refactor sınırları

Yeni `main.py` internal boundaries:

```text
_build_phase1_15m_feature_context
_evaluate_legacy_price_gate
_extend_phase1_breakout_rvol_features
_evaluate_legacy_rvol_gate
_extend_phase1_hourly_features
_evaluate_legacy_hourly_gate
_evaluate_legacy_oi_context
_phase_context_base_features
_phase_context_breakout_features
_build_scanner_feature_core
_build_legacy_candidate_result
```

## 6. Pre-refactor parity fixture

Fixture Stage-1.1 kodundan refactor öncesi üretildi.

```text
fixtureVersion: post-entry-stage2-scanner-parity-v1
preRefactorMainSha256:
495be4fdaf5b677f81d15edbd1fd8cc9a0fa1423472cec9f42fa9f594d0f6930

fixture semanticHash:
da0526e43f75192e8b312d7dfc52205b8410164c1d9d117531b57ad759ad0a2f
```

Freeze edilen 8 case:

```text
matchedComplete
priceChangeTooLow
priceChangeTooHigh
rvolTooLow
hourlyDataInsufficient
normalizedMoveTooLow
oiWindowMisaligned
partialExternalData
```

Nondeterministic stage-duration alanları fixture comparison dışında bırakıldı ve fixture metadata'sında listelendi.

## 7. Request parity

Pre/post exact logical request contract:

### price low/high/RVOL low

```text
historical ticker: 1
futures kline logical calls: 1
funding: 0
OI: 0
spot: 0
MarketStructure history: 0
```

### hourly/normalized reject

```text
funding: 0
OI: 0
spot: 0
MarketStructure: 0
```

### matched complete

```text
historical ticker: 1
futures kline logical calls: 3
funding: 1
OI: 1
spot: 1
MarketStructure history: 2
```

Sonuç: request count değişmedi.

## 8. Feature-core semantics

Core candidate threshold bilmiyor. Testte:

```text
priceChange1hPct = 0.4
relativeVolume15m = 0.7
```

yasal observation olarak serialize ediliyor ve hiçbir candidate decision üretilmiyor.

## 9. Future safety

Core recursive olarak outcome/MFE/MAE/future-label ve decision-key leakage'i reddeder. NaN/Infinity/bool numeric kabul edilmez. Nested breakout data defensive copy ile tutulur.

## 10. Source-of-truth testi

Scanner adapter'a verilen feature core ile result'ın raw alanları eşit doğrulandı. Ayrıca core içindeki kontrollü benzersiz `priceChange24hPct` değeri adapter result'a aynen taşındı; hidden recalculation yapılmadığı test edildi.


## 10.1 Error-order ve eski phase-1 context uyumluluğu

Refactor sırasında iki ek compatibility hardening yapıldı:

- Candle `open/high/low` parse işlemi candidate price/RVOL gate'lerinden önce yapılmıyor. `build_candle_shape_feature_context()` eski akıştaki gibi spot aşamasından sonra çağrılır. Böylece malformed candle gibi sınır durumlarda eski request/error ordering korunur.
- Bazı mevcut integration testleri `analyze_symbol()` fonksiyonuna Stage-1 biçiminde elle hazırlanmış `phase_1` context verebiliyor. `_phase_context_base_features()` ve `_phase_context_breakout_features()` yeni internal additive context yoksa eski context'ten shared core girdilerini deterministic olarak reconstruct eder. Production staged path yine yeni context'i doğrudan kullanır.

Bu fallback yeni scanner davranışı üretmez; yalnız mevcut `analyze_symbol(..., phase_1=...)` compatibility contract'ını korur.

## 11. Stage 0 regression

```text
expected:
dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d

actual:
dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d
```

PASS.

## 12. Stage 1 contract regression

Aşağıdaki Stage-1 domain SHA'ları birebir korundu:

```text
a3fa3f266451ca08c336c4f838b4c3fabaa76a22b64c7ead1c70295313fd3dab  post_entry_research/__init__.py
c03a22662c78499817afbeab703132a9c435f848f3d15cd2b74213fb01574ff8  post_entry_research/version.py
c04893047389bf68430b4072e97009eb84cf115d96bc16fa3f7f5c57ba7e83a1  post_entry_research/config.py
cd1d6a9e109473711eb0b526b03f923dedbce034d8e3443b000d48a97cef8399  post_entry_research/models.py
124d09f884a29b4ab9b0ef3623ec2d65ed8f9d077a1dc033459c497d36592d43  post_entry_research/analysis_contract.py
08116b88f129fd27df70062a03c184f6354359d42e26622206d514a007e1a07a  fixtures/post_entry_stage1_contract_v1.json
```

## 13. Current main SHA

```text
5517d7d8139c1bce78ca93d877595a2fcc2a82af3066a5d26e9e326300e0942e
```

Review hardening sırasında `main.py` yalnız shared core'a yeni internal `oiChangeAvailable/oiSampleCount` observation metadata'sını taşımak için değişti; legacy production JSON'a bu alanlar eklenmedi.

Byte değişimi Stage-2 refactor'ın beklenen sonucudur; semantic parity fixture exact davranış eşitliğini korur.

## 14. Test sonucu

```text
Stage 0:                9/9 PASS
Stage 1:               44/44 PASS
feature_snapshot:      21/21 PASS
Stage 2 integration:   29/29 PASS
Combined targeted:    103/103 PASS
Full project:         674/674 PASS
```

## 15. Runtime behavior changed?

```text
Legacy LONG scanner behavior: NO
Candidate thresholds changed: NO
Request count changed: NO
Stage0 semantic hash changed: NO
Stage1 domain contract changed: NO
Post-entry runtime started: NO
```

## 16. Bilinen kapsam sınırı

Stage 2 core current-time feature source-of-truth'tur; tracker/scheduler veya 4 saatlik path henüz yoktur. OI helper misaligned/missing observation'ı temsil edebilir, fakat production legacy evaluator eski uncertain semantics'i korur.

## 17. Clean package verification

Review-hardened Stage-2 ZIP ayrı klasöre extract edilerek paketin kendi içinden tekrar doğrulandı:

```text
SHA256SUMS:         441/441 PASS
Targeted suite:     103/103 PASS
Full project:       674/674 PASS
Python compile:       56/56 PASS
```

Paket doğrulaması scanner parity/request parity ve yeni core-contract hardening testlerini birlikte içerir.

## 18. Sonraki aşama

Stage 3 — Post-Entry Lifecycle Tracker & Scheduler.


## 19. Review hardening — future-safe research contract

Stage-2 bağımsız review sırasında production parity problemi değil, gelecekte Stage-4 collector tarafından kullanılacak shared-core contract'ında dört güvenilirlik açığı bulundu ve bu aşama kapanmadan düzeltildi.

### 19.1 OI unknown artık `%0` değildir

`build_oi_feature_context()` semantiği:

```text
0 sample  -> oiDataAvailable=false, oiChangeAvailable=false, change=null
1 sample  -> oiDataAvailable=true,  oiChangeAvailable=false, change=null
2+ sample -> raw data mevcut; oldest != 0 ise oiChangeAvailable=true ve change hesaplanır
```

Yeni internal observation metadata:

```text
oiSampleCount
oiChangeAvailable
```

Legacy evaluator aynı `sampleCount/window/oldest` kurallarıyla çalışmaya devam ettiği için production result/request parity değişmedi.

### 19.2 Future leakage guard semantic-family seviyesine çıkarıldı

Recursive guard artık yalnız sabit key listesiyle sınırlı değildir. Normalize edilmiş nested key'lerde en az şu aileleri reddeder:

```text
future* / *Future*
remaining*
outcome* / excursion*
tpSl*
takeProfit*
stopLoss*
*Mfe* / *Mae*
```

Review mutation seti (`futureLongMfe4h`, `futureLongMae1h`, `futureShortMfe4h`, `futureReturnPct`, `remainingLongMfePct`, `tpSlOutcome`, `takeProfitHit`, `stopLossHit`, `mfePct`, `maePct`) nested payload'da tek tek reddedilir.

### 19.3 `dataQuality=COMPLETE` artık gerçek bir garanti

Builder tüm declared feature-core alanlarını her zaman output mapping'e koyar; eksik alanlar `None` kalır. `COMPLETE` yalnız major current-time observation aileleri gerçekten mevcutsa ve `missingFeatures=[]` ise geçerlidir. Sadece identity + `COMPLETE` ile sparse core oluşturmak artık ValueError üretir.

`PARTIAL` ise explicit `missingFeatures` reason gerektirir ve OI/funding/spot/time-alignment availability flag'leriyle reason tutarlılığı doğrulanır. Eski manually-created phase-1 compatibility context'lerinde optional breakout-attempt convenience alanları PARTIAL contract'ı gereksiz yere bozmaz.

### 19.4 Temporal / look-ahead invariant'ları

Validator en az şunları zorunlu kılar:

```text
signalCandleOpenTime <= signalCandleCloseTime < analysisTimeMs
openInterestLatestTimestamp <= openInterestCutoffTime <= analysisTimeMs
```

Böylece future candle veya future OI cutoff yanlışlıkla core'a girerse artifact boundary'den önce fail olur.

## 20. Review hardening test sonucu

```text
Stage 0 + Stage 1 + Stage 2 targeted: 103/103 PASS
Full project:                          674/674 PASS
Stage 0 semantic hash:                unchanged / verified
Stage 2 8-case output parity:         PASS
Stage 2 8-case request parity:        PASS
```

Stage-1 domain/core dosyaları ve Stage-1 fixture SHA değerleri byte-identical kalmıştır.
