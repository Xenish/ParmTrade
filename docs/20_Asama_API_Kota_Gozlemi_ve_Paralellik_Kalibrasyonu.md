# Aşama 20 — API Kota Gözlemi ve Kota-Duyarlı Paralellik Kalibrasyonu



## 1. Amaç



Aşama 18 tamamlandıktan sonra ParmTrade’in nihai iş yükü üzerinde:



1. Futures genel request-weight kotasının ne kadarının gerçekten kullanılabildiğini,

2. Funding ve Open Interest özel kotalarının kullanım oranını,

3. Mevcut worker ve semaphore değerlerinin ağı, Binance limitlerini veya yerel CPU’yu ne ölçüde doyurduğunu,

4. Daha yüksek paralelliğin toplam batch süresini ne kadar azalttığını,

5. En yüksek güvenli paralellik profilinin ne olduğunu



ölçmek.



Hedef, bütün kotaları yapay biçimde %90’a doldurmak değildir.



Doğru hedef:



```text

Aynı sonucu en kısa sürede üretmek

+

429/418 oluşturmamak

+

gerçek bir API kotası darboğazsa %85 civarında kullanmak

```



olmalıdır.



Bir endpoint için yeterli gerçek iş yoksa düşük kota kullanımı başarısızlık sayılmamalıdır:



```text

quotaLimited  = kota nedeniyle daha hızlı çalışamıyor

demandLimited = iş yükünde kotayı dolduracak kadar istek yok

networkLimited = ağ gecikmesi throughput'u sınırlıyor

cpuLimited = yerel hesaplama/JSON/lifecycle işlemleri sınırlıyor

```



Bu dört durum ayrı raporlanmalıdır.



---



# 2. Güncel kota hedefleri



## Futures genel request weight



Güncel limit:



```text

2.400 weight / dakika / IP

```



Test hedefleri:



```text

%85 = 2.040 weight/dakika

%90 = 2.160 weight/dakika

```



Kullanım kesinlikle sabit 2.400 varsayımıyla yönetilmemeli. Run başlangıcında `/fapi/v1/exchangeInfo` içindeki `rateLimits` okunarak gerçek limit keşfedilmelidir.



## Funding özel kotası



```text

500 istek / 5 dakika / IP

```



Hedef aralık:



```text

%85 = 425 istek / 5 dakika

%90 = 450 istek / 5 dakika

```



## Historical OI özel kotası



```text

1.000 istek / 5 dakika / IP

```



Hedef aralık:



```text

%85 = 850 istek / 5 dakika

%90 = 900 istek / 5 dakika

```



## Güvenlik sınırları



```text

Normal hedef:       %80–85

Kontrollü test:     %85–90

Hard ceiling:       %90

Emergency ceiling:  %92

```



Program `%92` seviyesine ulaştığında yeni istek göndermeyi durdurmalıdır.



```text

429 → profil başarısız, Retry-After uygulanır

418 → bütün probe testi anında durdurulur

```



%100 kotaya ulaşmayı veya 429 üretmeyi başarı kriteri olarak kullanma.



---



# 3. Mevcut kodda eksik olan ölçümler



Mevcut `RequestMetrics` şunları tutuyor:



```text

historicalTickerRequestCount

futures15mRequestCount

fundingRequestCount

openInterestRequestCount

spotKlineRequestCount

outcomeRequestCount

retryCount

rateLimitCount

```



Bunlar korunmalı fakat yeterli değildir.



Örneğin:



```text

limit=30 kline isteği   → 1 request

limit=1000 kline isteği → 1 request

```



olarak sayılıyor. Oysa request weight’leri farklıdır.



Yeni telemetri aşağıdakileri de kaydetmelidir:



```text

estimatedRequestWeight

reportedUsedWeight

reportedWeightLimit

weightUtilizationPct

responseLatencyMs

responseBodyBytes

httpStatus

retryAfterSeconds

endpointFamily

requestStartedAtUtc

requestCompletedAtUtc

concurrencyAtRequest

queueWaitMs

```



---



# 4. Yeni RateLimitTelemetry sözleşmesi



Thread-safe yeni sınıf:



```python

class RateLimitTelemetry:

    ...

```



En az şu görevleri yapmalıdır:



1. Her HTTP response header’ını okumak.

2. Tüm `X-MBX-USED-WEIGHT-*` header’larını yakalamak.

3. Genel limitleri exchangeInfo’dan almak.

4. Endpoint’e göre tahmini request weight hesaplamak.

5. Funding ve OI için yerel rolling-window sayaçları tutmak.

6. Latency, response size, retry ve HTTP status kaydetmek.

7. Concurrent request sayısını ölçmek.

8. Stage ve endpoint bazlı aggregate üretmek.



## Response header takibi



Case-insensitive şekilde:



```text

X-MBX-USED-WEIGHT-1M

X-MBX-USED-WEIGHT-1S

X-MBX-USED-WEIGHT-5M

Retry-After

```



gibi mevcut bütün ilgili header’lar okunmalı.



Yalnız `1M` adına güvenme; dönen tüm `X-MBX-USED-WEIGHT-*` header’larını generic olarak sakla.



Örnek:



```json

{

  "reportedLimits": {

    "futuresRequestWeight1m": 2400

  },

  "reportedUsage": {

    "futuresUsedWeight1m": 1734

  },

  "utilization": {

    "futuresWeight1mPct": 72.25

  }

}

```



---



# 5. Endpoint kota registry



Makine tarafından okunabilir bir sözleşme oluştur:



```python

ENDPOINT_QUOTA_REGISTRY = {

    "FUTURES_REQUEST_WEIGHT": {

        "source": "EXCHANGE_INFO",

        "scope": "IP"

    },

    "FUNDING_HISTORY_5M": {

        "paths": [

            "/fapi/v1/fundingRate",

            "/fapi/v1/fundingInfo"

        ],

        "limit": 500,

        "windowSeconds": 300,

        "scope": "IP"

    },

    "OPEN_INTEREST_HISTORY_5M": {

        "paths": [

            "/futures/data/openInterestHist"

        ],

        "limit": 1000,

        "windowSeconds": 300,

        "scope": "IP"

    }

}

```



Özel kotalar header’dan kesin biçimde okunamadığı için uygulama kendi gönderdiği istekler üzerinden rolling counter tutmalıdır.



Ancak bu sayaç yalnız ParmTrade’in kullanımını bilir. Aynı dış IP’den başka bir Binance programı çalışıyorsa özel kota kullanımının gerçek toplamı bilinemez.



Bu nedenle kota testi sırasında:



```text

aynı IP üzerinde başka Binance REST istemcisi çalışmamalı

```



şartı metadata’ya yazılmalıdır.



---



# 6. Request weight tahmincisi



Saf fonksiyon:



```python

def estimate_request_weight(base_url, path, params):

    ...

```



Kline için:



```text

LIMIT [1,100)     → 1

LIMIT [100,500)   → 2

LIMIT [500,1000]  → 5

LIMIT >1000       → 10

```



Bütün ParmTrade endpoint’leri registry içinde açık biçimde tanımlanmalı.



Bilinmeyen endpoint için sessizce sıfır kullanma:



```text

estimatedWeight = null

weightEstimationQuality = UNKNOWN

```



olarak raporla.



Header’daki gerçek artışla tahmini ağırlık karşılaştırılabilir:



```text

reportedWeightDelta

estimatedOwnWeight

unexplainedWeightDelta

```



`unexplainedWeightDelta` pozitifse aynı IP’de başka program, dakika penceresi davranışı veya bilinmeyen endpoint ağırlığı olabilir.



Bu fark kesin dış kullanım miktarı olarak yorumlanmamalıdır.



---



# 7. Telemetri artifact’leri



Yeni artifact’ler:



```text

api_quota_telemetry.jsonl

api_quota_windows.jsonl

api_quota_summary.json

parallel_benchmark.json

```



## `api_quota_telemetry.jsonl`



Probe modunda her mantıksal isteği kaydeder:



```json

{

  "requestId": "...",

  "stage": "HISTORICAL_TICKER",

  "endpointFamily": "FUTURES_KLINE",

  "path": "/fapi/v1/klines",

  "symbol": "BTCUSDT",

  "interval": "1h",

  "limit": 99,

  "estimatedWeight": 1,

  "httpAttemptCount": 1,

  "httpStatus": 200,

  "latencyMs": 184.7,

  "queueWaitMs": 12.3,

  "responseBytes": 21420,

  "usedWeight1m": 1722,

  "weightLimit1m": 2400,

  "weightUtilizationPct": 71.75,

  "startedAtUtc": "...",

  "completedAtUtc": "..."

}

```



Query parametrelerinin tamamını yazma. Yalnız güvenli alanlar:



```text

symbol

interval

limit

startTime

endTime

```



saklanabilir.



## `api_quota_windows.jsonl`



Her bir veya beş saniyelik aggregate:



```json

{

  "windowStartedAtUtc": "...",

  "windowSeconds": 5,

  "requestCount": 87,

  "estimatedWeight": 87,

  "maxUsedWeight1m": 1904,

  "maxUtilizationPct": 79.33,

  "fundingRequestsLast5m": 42,

  "oiRequestsLast5m": 39,

  "averageLatencyMs": 203,

  "p95LatencyMs": 412,

  "maxActiveRequests": 12

}

```



## `api_quota_summary.json`



Run sonu:



```json

{

  "classification": "QUOTA_LIMITED",

  "generalWeight": {

    "limit": 2400,

    "peakUsed": 2054,

    "peakUtilizationPct": 85.58,

    "p95UtilizationPct": 83.1,

    "secondsInTargetBand": 94,

    "targetBandPct": [80, 90]

  },

  "funding5m": {

    "limit": 500,

    "peakOwnRequests": 168,

    "peakUtilizationPct": 33.6,

    "classification": "DEMAND_LIMITED"

  },

  "openInterest5m": {

    "limit": 1000,

    "peakOwnRequests": 166,

    "peakUtilizationPct": 16.6,

    "classification": "DEMAND_LIMITED"

  },

  "errors": {

    "http429": 0,

    "http418": 0,

    "retryCount": 2

  }

}

```



---



# 8. Telemetri yazım performansı



Her HTTP worker doğrudan dosyaya yazmamalıdır.



Aksi halde dosya lock’u yeni darboğaz oluşturabilir.



Önerilen:



```text

HTTP workers

→ thread-safe queue

→ tek telemetry writer thread

→ buffered JSONL write

```



Normal batch modunda bütün request trace’i zorunlu olmamalı.



Modlar:



```text

OFF

SUMMARY

FULL_TRACE

```



Varsayılan:



```text

SUMMARY

```



Quota benchmark sırasında:



```text

FULL_TRACE

```



kullanılmalı.



---



# 9. Yeni paralellik konfigürasyonu



Mevcut worker’lar:



```text

tickerWorkers

fundingWorkers

analysisWorkers

```



korunmalı.



Yeni alanlar:



```text

phase1Workers

phase2Workers

outcomeWorkers

tpSlEvaluationWorkers

```



Aynı worker sayısı phase 1 ve phase 2 için kullanılabilir fakat ölçümde ayrı görünmeleri daha faydalıdır.



Önerilen config:



```python

@dataclass(frozen=True)

class ParallelExecutionConfig:

    ticker_workers: int

    phase1_workers: int

    funding_workers: int

    phase2_workers: int

    outcome_workers: int

    tp_sl_workers: int



    kline_concurrency: int

    funding_concurrency: int

    oi_concurrency: int

    spot_concurrency: int

    outcome_kline_concurrency: int

```



Endpoint semaphore’ları module-level sabit nesneler olmaktan çıkarılmalı. Run config’e göre oluşturulan bir limiter registry kullanılmalı.



Örnek:



```python

class EndpointConcurrencyRegistry:

    ...

```



Bu değişiklik test profilleri arasında process yeniden başlatmadan limit değiştirmeyi kolaylaştırır.



---



# 10. Outcome ve TP/SL paralelleştirmesi



Mevcut kod lifecycle ve snapshot outcome kayıtlarını sembole göre gruplayıp mumları run-local cache ile tekrar kullanıyor. Bu doğru ve korunmalı.



Fakat sembol grupları seri değerlendiriliyor.



Aşama 20’de:



```text

BTCUSDT outcome grubu

ETHUSDT outcome grubu

SOLUSDT outcome grubu

...

```



kontrollü biçimde paralel çalıştırılmalıdır.



Doğru yapı:



```text

Sembol bazında paralel fetch/evaluation

→ aynı sembol içinde lifecycle + snapshot + TP/SL ortak candle seti

→ sonuçları ana thread’de deterministik olarak uygula

```



Kritik kurallar:



* Aynı sembol için iki ayrı outcome kline isteği yarışmamalı.

* `ACTIVE_EVALUATION_CANDLE_CACHE` thread-safe hale getirilmeli.

* Cache yalnız run-local kalmalı.

* Persistent cache eklenmemeli.

* Lifecycle ve snapshot kayıtları aynı mum setini kullanmalı.

* Point’ler hâlâ sequential kalmalı.

* Outcome result ordering deterministik olmalı.



---



# 11. Kota-duyarlı limiter



İlk uygulamada doğrudan tamamen adaptif moda geçme.



Üç mod:



```text

OBSERVE_ONLY

FIXED_PROFILE

ADAPTIVE_PROBE

```



## OBSERVE_ONLY



Mevcut paralellik değiştirilmez.



Yalnız ölçüm yapılır.



Bu mod Aşama 20’nin ilk doğrulama modudur.



## FIXED_PROFILE



CLI üzerinden açık worker/semaphore değerleri kullanılır.



Örnek:



```bash

python main.py \

  --from "..." \

  --to "..." \

  --step 15m \

  --quota-mode fixed \

  --parallel-profile p2

```



## ADAPTIVE_PROBE



Yalnız benchmark/probe için.



Basit AIMD davranışı:



```text

Backlog var + kullanım <%70 + 429 yok

→ concurrency +1



Kullanım %70–85

→ concurrency korunur



Kullanım %85–88

→ yeni submit yavaşlatılır



Kullanım >%88

→ concurrency %20 azaltılır



Kullanım >=%92

→ submit pause



429

→ concurrency yarıya iner

→ Retry-After uygulanır

```



Adaptive davranış sonucu veya sinyal matematiğini değiştirmemelidir.



---



# 12. Test profilleri



Mevcut profile `P0` olarak dondur:



```text

P0 BASELINE

tickerWorkers = 8

phase1Workers = 8

fundingWorkers = 4

phase2Workers = 8



klineConcurrency = 8

fundingConcurrency = 4

oiConcurrency = 6

spotConcurrency = 4



outcomeWorkers = 1

tpSlWorkers = 1

```



Önerilen başlangıç profilleri:



| Profil | Ticker | Phase 1 | Funding | Phase 2 | Kline | Funding sem. | OI sem. | Spot sem. | Outcome |

| ------ | -----: | ------: | ------: | ------: | ----: | -----------: | ------: | --------: | ------: |

| P0     |      8 |       8 |       4 |       8 |     8 |            4 |       6 |         4 |       1 |

| P1     |     10 |      10 |       5 |      10 |    10 |            5 |       7 |         5 |       4 |

| P2     |     12 |      12 |       6 |      12 |    12 |            6 |       8 |         6 |       6 |

| P3     |     16 |      16 |       8 |      16 |    16 |            8 |      10 |         8 |       8 |



P3 doğrudan çalıştırılmamalı.



Geçiş:



```text

P0 başarılı

→ P1



P1 peak kullanım <%75 ve 429 yok

→ P2



P2 peak kullanım <%80 ve latency bozulmuyor

→ P3

```



Her profil için worker sayısının yükselmesi zorunlu hızlanma anlamına gelmez. Latency, queue wait veya rate-limit wait artıyorsa profil reddedilmelidir.



---



# 13. Benchmark kapsamları



Tek bir toplam süre yeterli değildir.



Üç benchmark evreni:



## SCAN_ONLY



```text

Historical ticker

Phase 1

Funding

OI/spot detailed analysis

Lifecycle apply

```



Snapshot outcome ve TP/SL kapatılır.



Amaç tarama paralelliğini ölçmek.



## EVALUATION_ONLY



Mevcut tamamlanmış run artifact’leri üzerinden:



```text

Lifecycle outcomes

Snapshot outcomes

TP/SL simulations

```



çalıştırılır.



Amaç yeni outcome worker’larını ölçmek.



Scanner sonuçları yeniden üretilmemeli.



## FULL_RUN



Bütün Aşama 10–19 özellikleri açık nihai workload.



Nihai seçim FULL_RUN sonucuna göre yapılır.



---



# 14. Test prosedürü



## Ön koşul



* Aynı dış IP üzerinde başka Binance REST programı çalışmamalı.

* Başka ParmTrade batch’i lock ile engellenmeli.

* Test aralığı ve model config hash bütün profillerde aynı olmalı.

* Mümkünse aynı makine ve aynı ağ kullanılmalı.

* Karşılaştırılan run’larda decision mode aynı olmalı.



## Küçük kalibrasyon



İlk test:



```text

75 dakika / 6 point

```



Her profil aynı tarih aralığında çalıştırılır.



Profile başlamadan önce genel used-weight düşük seviyeye inene kadar beklenir:



```text

başlangıç utilization <= %10

```



Özel 5 dakikalık sayaçlar için önceki profil kullanımının pencere dışına çıkması beklenmelidir.



## Nihai validasyon



En iyi iki profil:



```text

24 saat / 97 point

```



üzerinde karşılaştırılır.



Tek run sonucuna güvenme. En iyi profil en az iki kez çalıştırılmalı veya farklı iki gün üzerinde doğrulanmalıdır.



---



# 15. Ölçülecek metrikler



## Süre



```text

totalDurationSeconds

averagePointDuration

medianPointDuration

p95PointDuration

tickerStageDuration

phase1StageDuration

fundingStageDuration

phase2StageDuration

lifecycleApplyDuration

checkpointDuration

outcomeEvaluationDuration

tpSlEvaluationDuration

```



## API



```text

requestCount

estimatedWeight

reportedUsedWeight

peakUtilizationPct

p95UtilizationPct

secondsIn80To90Band

fundingRequestsRolling5m

oiRequestsRolling5m

http429Count

http418Count

retryCount

```



## Ağ



```text

averageLatencyMs

medianLatencyMs

p95LatencyMs

p99LatencyMs

responseBytes

timeoutCount

connectionErrorCount

```



## Paralellik



```text

configuredWorkers

configuredSemaphoreLimit

maxActiveRequests

averageActiveRequests

averageQueueWaitMs

p95QueueWaitMs

workerIdlePct

```



## Verimlilik



```text

completedPointsPerMinute

completedPointsPer1000Weight

secondsPerPoint

signalsPer1000Weight

snapshotsEvaluatedPerOutcomeRequest

tpSlSimulationsPerOutcomeRequest

```



---



# 16. Profil sınıflandırması



Her profil için:



```text

QUOTA_LIMITED

DEMAND_LIMITED

NETWORK_LIMITED

CPU_LIMITED

SERIAL_SECTION_LIMITED

UNSTABLE

```



üretilmelidir.



Örnek kurallar:



## QUOTA_LIMITED



```text

peak utilization >= %80

ve

queue backlog var

ve

worker artırımı süreyi azaltmıyor

```



## DEMAND_LIMITED



```text

queue boş

ve

kota kullanımı düşük

```



## NETWORK_LIMITED



```text

kota kullanımı düşük

ve

worker artırınca latency ciddi yükseliyor

ve

throughput artmıyor

```



## SERIAL_SECTION_LIMITED



```text

HTTP aşamaları hızlandı

ama lifecycle/checkpoint/evaluation seri süreleri toplamı taşıyor

```



---



# 17. Başarı kriteri



Aşama 20’nin başarı kriteri:



```text

429 = 0

418 = 0

result regression = 0

peak general utilization <= %90

p95 general utilization <= %85

batch süresi baseline'dan anlamlı ölçüde düşük

```



Önerilen minimum performans kapısı:



```text

6-point run:  en az %15 hızlanma

24-hour run: en az %10 hızlanma

```



Daha yüksek worker profilinin hızlanması `%5` altında kalıyorsa daha düşük profil seçilmeli.



---



# 18. Doğruluk invariant’ları



Bütün profillerde şu alanlar birebir aynı olmalı:



```text

matched symbols

rejection reasons

legacy score

shadow scores

WATCH/CONFIRMED

opportunity type

market phase

lifecycle events

snapshot outcomes

TP/SL results

analysis lab sonuçları

V2 decision sonuçları

```



Yalnız şu alanlar farklı olabilir:



```text

timing

request ordering

telemetry

worker/concurrency metadata

request usage

```



Sembol sonuç sırası deterministik kalmalıdır.



---



# 19. Testler



En az aşağıdaki testler eklenmeli:



1. Response weight header’ları case-insensitive okunur.

2. Futures limit exchangeInfo’dan keşfedilir.

3. Kline request-weight hesapları doğru.

4. Funding rolling 5m sayacı doğru.

5. OI rolling 5m sayacı doğru.

6. Eski timestamp’ler rolling window’dan çıkarılır.

7. Başka thread’lerden increment güvenlidir.

8. 429 Retry-After uygulanır.

9. 418 probe’u durdurur.

10. %90 hard ceiling yeni submit’i durdurur.

11. %92 emergency ceiling pause oluşturur.

12. Observe mode paralelliği değiştirmez.

13. Fixed profile doğru worker/semaphore değerlerini kullanır.

14. Outcome sembolleri kontrollü paralel çalışır.

15. Aynı sembol için tek evaluation candle fetch yapılır.

16. Lifecycle/snapshot/TP-SL aynı candle cache’i paylaşır.

17. Parallel ve sequential sonuçlar eşdeğerdir.

18. Point’ler sequential kalır.

19. Telemetry writer worker’ları bloklamaz.

20. Full trace duplicate requestId üretmez.

21. Interrupted run telemetriyi korur.

22. Resume telemetri sayaçlarını double-count etmez.

23. Failed point special-quota global maliyetinde görünür.

24. Completed benchmark ile failed request maliyeti karıştırılmaz.

25. Profil raporu bottleneck sınıflandırması üretir.

26. Aynı profile aynı fixture deterministik rapor üretir.

27. LIVE dosyaları batch probe tarafından değiştirilmez.

28. Mevcut bütün testler geçer.



---



# 20. Uygulama sırası



## Aşama 20A — Gözlem



* RateLimitTelemetry

* Header parsing

* ExchangeInfo limit discovery

* Special quota rolling counters

* Latency ve response size

* Telemetry artifact’leri

* Hiçbir worker değeri değişmez



Önce mevcut P0 profiliyle ölçüm alınır.



## Aşama 20B — Paralellik genişletme



* Outcome workers

* TP/SL evaluation workers

* Thread-safe run-local candle cache

* Dynamic endpoint limiter registry

* CLI parallel profiles



## Aşama 20C — Fixed-profile benchmark



* P0/P1/P2/P3

* SCAN_ONLY

* EVALUATION_ONLY

* FULL_RUN

* Regression karşılaştırması



## Aşama 20D — Adaptive probe



Yalnız fixed-profile sonuçları güvenliyse:



* quota-aware submission

* AIMD concurrency

* hard ceiling

* 429/418 circuit breaker



## Aşama 20E — Nihai seçim



Çıktı:



```json

{

  "recommendedProfile": "P2",

  "recommendedMode": "FIXED_PROFILE",

  "adaptiveModeReady": false,

  "reasons": [

    "P2 reduced 24h runtime by 24%",

    "P3 increased p95 latency without meaningful speed gain",

    "No HTTP 429 or 418 observed",

    "General weight utilization peaked at 86%",

    "Funding and OI were demand-limited"

  ]

}

```



Adaptive mod otomatik olarak production varsayılanı yapılmamalı. Kullanıcı onayından sonra etkinleştirilmelidir.



---



# 21. Önerilen dosya yapısı



`main.py` daha fazla büyütülmemeli.



```text

api_quota.py

parallel_profiles.py

quota_benchmark.py

test_api_quota.py

test_parallel_profiles.py

```



Önerilen sorumluluk:



```text

api_quota.py

→ telemetry, limit discovery, rolling windows, limiter



parallel_profiles.py

→ profile config ve doğrulama



quota_benchmark.py

→ run karşılaştırması ve tavsiye raporu



main.py

→ entegrasyon noktaları

```



---



# 22. Net karar



Aşama 20’nin ana sorusu:



```text

“Bütün kotaları %90 kullanıyor muyuz?”

```



değil, şu olmalıdır:



```text

“Gerçek iş kuyruğu varken, sonucu değiştirmeden ve 429 üretmeden,

darboğaz olan kotayı güvenli biçimde %80–90 aralığında kullanabiliyor muyuz?”

```



Beklentim:



```text

Futures general weight:

%80–90 seviyesine ulaşmak muhtemelen mümkün.



Funding özel kotası:

Stage 9 late-fetch nedeniyle çoğu run'da demand-limited kalabilir.



OI özel kotası:

Benzer biçimde demand-limited kalması muhtemel.



Outcome/TP-SL:

Yeni sembol-paralelliği süreyi anlamlı biçimde azaltabilir;

genel kline weight kotasını asıl yükseltecek yeni bölüm burası olabilir.

```



Funding ve OI kotalarının düşük kullanılması, gereksiz istek göndermediğimiz için olumlu bir sonuç olabilir.

