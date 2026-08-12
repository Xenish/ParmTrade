# Aşama 20A–20E — API Kota Gözlemi ve Profil Kalibrasyonu

## Kapsam

Aşama 20 operasyonel performans katmanıdır. Scanner karar matematiğini, outcome matematiğini veya TP/SL matematiğini değiştirmez.

```text
decisionMode = LEGACY
STAGE20_VERSION = 1.1
```

## Çalışma modları

### Kota modu

- `OBSERVE_ONLY`: Admission ölçülür ancak istekler yavaşlatılmaz.
- `FIXED_PROFILE`: Seçilen P0/P1/P2 profili run boyunca sabittir.
- `ADAPTIVE_PROBE`: İki sağlıklı point sonrasında bir üst profile geçer; sorun olduğunda bir önceki profile düşer.

### Telemetri modu

```text
OFF
SUMMARY
FULL_TRACE
```

### Benchmark kapsamı

```text
SCAN_ONLY
EVALUATION_ONLY
FULL_RUN
```

## Paralellik profilleri

| Profil | Ticker | Phase 1 | Funding | Phase 2 | Outcome | TP/SL | Post-entry | Kline | Funding sem. | OI sem. | Spot sem. | Outcome kline |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| P0 | 8 | 8 | 4 | 8 | 1 | 1 | 3 | 8 | 4 | 6 | 4 | 4 |
| P1 | 10 | 10 | 5 | 10 | 4 | 4 | 3 | 10 | 5 | 7 | 5 | 6 |
| P2 | 12 | 12 | 6 | 12 | 6 | 6 | 3 | 12 | 6 | 8 | 6 | 8 |
| P3 | 16 | 16 | 8 | 16 | 8 | 8 | 3 | 16 | 8 | 10 | 8 | 10 |

P3 doğrudan başlatılamaz.

`--post-entry-workers 1..4` yalnız Stage-4 farklı-sembol acquisition paralelliğini
override eder. Worker sayısı semantic post-entry config hash'ine katılmaz ve
`parallelExecution.postEntryWorkers` ile `postEntryWorkersSource` metadata
alanlarında kaydedilir. Research pass
adaptive promotion yapmaz; ilk rollout'ta bütün profiller pass boyunca `3` worker
kullanır. `4` worker yalnız açık CLI override ile, canlı quota/latency kabulü için
denenebilir. Resume sırasında kaynağı `CLI_OVERRIDE` olarak doğrulanamayan legacy
worker `4` metadata'sı otomatik olarak profil üst sınırı `3`e indirilir.

Research limiter'ın general request-weight limiti scanner telemetry modundan bağımsız
olarak catalog `exchangeInfo` yanıtından keşfedilir. Kesinti sonrasında research
request-family sayaçları ve telemetry aggregate'leri kümülatif devam eder; canlı
reported-weight ve funding/OI rolling-window state'i artifact içindeki `resumeState`
ile yeniden kurulur. Scanner özeti yalnız canlı güvenlik state'i olarak seed edilir,
research aggregate sayılarına eklenmez.

Research artifact collector'ın durable sınırlarında `IN_PROGRESS`, scope kapanışında
`FINAL` checkpoint taşır. Resume aggregate'i request/weight yanında latency, queue,
parallelism, utilization ve önceki hata sınıflandırmasını da korur. Resume metadata
worker değeri coercion uygulanmadan doğrulanır; bool, float ve numeric string kabul
edilmez.

## İki-point profil geçişi

```text
P0 point 1 → HOLD
P0 point 2 → P1
P1 point 1 → HOLD
P1 point 2 → P2
P2 point 1 → HOLD
P2 point 2 → P3
```

Kota baskısı, 429/418, point failure, timeout, bağlantı hatası veya anlamlı latency/wall-time bozulması görülürse beklemeden yalnız bir kademe geri düşülür.

## Concurrency-safe quota admission

Admission, kontrol ve rezervasyonu aynı lock altında yapar.

### Futures general request-weight

```text
projected =
reportedUsedWeight
+ inflightEstimatedFuturesWeight
+ newEstimatedWeight
```

`projected / limit >= %90` olduğunda yeni reservation verilmez.

### Funding ve OI özel pencereleri

```text
projected =
rollingSentCount
+ pendingReservations
+ 1
```

Reservation yaşam döngüsü:

1. Admission aynı lock altında kapasiteyi ayırır.
2. Endpoint semaphore beklenirken rezervasyon görünür kalır.
3. Network çağrısından hemen önce special reservation rolling sent kaydına çevrilir.
4. Unsent cancellation bütün rezervasyonu serbest bırakır.
5. Response, 429, 418 veya network error sonunda general inflight reservation serbest bırakılır.
6. Gerçekten gönderilmiş Funding/OI maliyeti rolling pencerede kalır.

## Spot/Futures quota-domain ayrımı

Spot ve Futures aynı isimli `X-MBX-USED-WEIGHT-*` header'ları döndürebilir, fakat farklı kota alanlarıdır.

Spot request event'lerinde:

```text
futuresUsedWeight1m = null
futuresWeightUtilizationPct = null
spotUsedWeightHeaders = {...}
```

`byEndpointFamily.SPOT_*` aggregate'leri Futures peak/p95 utilization taşımaz. Resume edilen eski Stage 20 özetleri de bu kurala göre normalize edilir.

## Point zaman sözleşmesi

Her timeline point'i şu alanları taşır:

```text
pointDurationSeconds
scanDurationSeconds
lifecycleRebuildDurationSeconds
snapshotRebuildDurationSeconds
tpSlRebuildDurationSeconds
checkpointDurationSeconds
postPointProcessingDurationSeconds
pointWallDurationSeconds
```

Anlamları:

- `pointDurationSeconds`: backward-compatible eski pre-postprocessing süre.
- `scanDurationSeconds`: yalnız `run_historical_snapshot()`.
- `postPointProcessingDurationSeconds`: scan sonrası lifecycle/snapshot/TP-SL/checkpoint bölümü.
- `pointWallDurationSeconds`: point başlangıcından core per-point artifact checkpoint'leri tamamlanana kadar geçen süre.

Timing alanlarını artifact'e yazan son küçük instrumentation flush, ölçümün kendi içine sonsuz biçimde girmemesi için wall interval dışındadır ve metadata'da açıkça belirtilir.

ETA, point ortalaması ve profil benchmark'ı `pointWallDurationSeconds` kullanır.
Post-entry worker benchmark'ı ise finalization içindeki yalnız
`POST_ENTRY_STAGE_4.durationSeconds` ölçümünü kullanır; bu değer
`parallel_benchmark.json.postEntryCollectionDurationSeconds` alanına taşınır.

## Tek-run ve cross-run benchmark ayrımı

Tek adaptive/fixed run, farklı tarih point'lerindeki profilleri gerçek profil benchmark'ı olarak karşılaştırmaz:

```text
recommendedProfile = null
recommendationQuality = SINGLE_RUN_NOT_CROSS_PROFILE_VALIDATED
```

Güvenilir öneri için aynı workload üzerinde ayrı `FIXED_PROFILE` run'ları karşılaştırılır:

```bash
python3 quota_benchmark.py \
  --compare-runs \
    backtest_runs/<P0-run> \
    backtest_runs/<P1-run> \
    backtest_runs/<P2-run> \
  --comparison-kind AUTO \
  --output profile_comparison.json
```

Zorunlu eşitlikler:

```text
effectiveFromUtc/effectiveToUtc
stepMinutes
pointCount
benchmarkScope
model configHash
decisionMode
source workload fingerprint
semantic result fingerprint
```

Yalnız `COMPLETED`, failed-point içermeyen ve `FIXED_PROFILE` modunda üretilmiş run'lar kabul edilir.

### Post-entry worker karşılaştırması

Aynı scanner profili ve workload ile `--post-entry-workers 1`, `3` ve `4`
run'ları üretildiğinde aynı CLI karşılaştırma eksenini otomatik olarak
`POST_ENTRY_WORKERS` seçer. Güvenilir worker raporu:

```text
recommendationQuality = CROSS_POST_ENTRY_WORKER_VALIDATED
```

Karşılaştırma yalnız Stage-4 süresini ve `post_entry_api_quota_summary.json`
quota/error metriklerini kullanır. Feature path, MarketStructure raw, tracker state,
collection summary ve progress dosyalarının SHA-256 değerleri ile request-family
sayaçları birebir eşleşmezse rapor reddedilir. Worker `3`, worker `1`e göre en az
`%40` hızlanmalıdır; worker `4` ancak worker `3`e göre ayrıca en az `%5` kazanç
sağlarsa önerilebilir.

## Profil seçim kapıları

Bir yüksek profil ancak:

- 429/418 üretmiyorsa,
- peak utilization `%90`ı aşmıyorsa,
- p95 utilization `%85`i aşmıyorsa,
- önceki güvenli profile göre en az `%5` hızlanıyorsa,
- 6 point'te baseline'a göre en az `%15`,
- 97 point'te baseline'a göre en az `%10` hızlanıyorsa

önerilebilir.

Bir önceki mevcut profil güvenlik kapısını geçmezse daha yüksek profile sıçranmaz.

Güvenilir sonuç:

```text
recommendationQuality = CROSS_PROFILE_VALIDATED
```

## Outcome ve TP/SL paralelliği

Outcome ve TP/SL sembol grupları kontrollü paralel çalışır. Aynı sembolde lifecycle/snapshot outcome ve TP/SL aynı thread-safe run-local candle setini paylaşır. Point'ler sequential, sonuç sırası deterministik kalır.

## Gerçek benchmark prosedürü

1. Aynı makine, ağ ve dış IP.
2. Başka Binance REST istemcisi çalışmamalı.
3. Aynı tarih aralığı, step, model config ve benchmark scope.
4. Önce ayrı P0/P1/P2 6-point fixed run'ları.
5. Cross-run comparator ile kalibrasyon raporu.
6. En iyi iki profil için ayrı 97-point run.
7. Cross-run final comparator.
8. Nihai profil en az iki run veya farklı iki günde doğrulanmalı.

Post-entry worker seçimi için profil prosedüründen ayrı olarak aynı P0 workload'u
`--post-entry-workers 1`, `3`, `4` ile üç kez çalıştırın ve run klasörlerini aynı
`--compare-runs` çağrısına verin. Scanner profillerini değiştirmek worker ölçümünü
confound edeceği için bu üç run'ın `parallelProfile` değeri aynı kalmalıdır.

Adaptif mod production varsayılanı değildir.
