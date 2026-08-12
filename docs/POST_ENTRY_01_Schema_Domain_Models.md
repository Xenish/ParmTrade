# ParmTrade — Post-Entry Research Engine
## AŞAMA 1: Schema, Config ve Domain Models Uygulama Planı

**Durum:** Uygulamaya hazır  
**Önkoşul:** Post-Entry Stage 0 v1.1 Baseline Freeze — **PASS**  
**Amaç:** Henüz runtime entegrasyonu yapmadan, ileride Full Post-Entry Feature Path'in kullanacağı deterministik ve future-safe veri sözleşmesini kurmak.

---

# 1. Bu aşamanın amacı

Aşama 1 yalnızca **domain contract** oluşturacaktır.

Bu aşamada sistem:

- bir LONG lifecycle için post-entry araştırma planının kimliğini tanımlayabilecek,
- T0'dan T+240 dakikaya kadar planlanan snapshot zamanlarını deterministik hesaplayabilecek,
- her planlanan snapshot için deterministik `pathSnapshotId` üretebilecek,
- config'i versioned ve hash'lenebilir biçimde temsil edebilecek,
- JSON'a deterministik/temiz şekilde serialize edebilecek,
- canlı feature contract ile future research label contract'ının ileride birbirine karışmasını önleyecek temel sözleşmeyi sağlayacak.

**Ancak bu aşamada hiçbir gerçek market datası toplanmayacak, hiçbir lifecycle takip edilmeyecek ve `main.py` yeni package'i kullanmayacaktır.**

---

# 2. Stage 0 PASS referansı

Aşama 1 uygulamasına başlanırken aşağıdaki Stage 0 v1.1 durumu korunmalıdır:

```text
Stage-0 targeted tests: 9/9 PASS
Full project tests:     580/580 PASS
Python compile:         PASS
SHA256SUMS:             PASS
Stage-0 semanticHash:   dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d
```

Aşama 1 sonunda Stage 0 fixture **değişmemelidir**.

Korunacak dosya hash'leri:

```text
main.py
495be4fdaf5b677f81d15edbd1fd8cc9a0fa1423472cec9f42fa9f594d0f6930

candidate_variants.py
40d417e0370a2ea8bbfda578c789fda0d4a04750f78f4f056940e89cd9920d9d

mfe_path.py
f527333e30db379b79bfa8d16a610287a8ce67e67ffee64a0232a2f61cb607ac

tp_sl.py
baddab675c6c735e66a3f75d155bfecdacd986e376eca35a874ab7db91d74eac

backtest_lab.py
e426d96243b96f7e531473dae95cbd8d8e815b9ce62daf5315c63c6e3ff60ada

stage0_baseline.py
6e32d9a39b4a4f0fc9b5b7b08d7ad14426ab7284764deeefff467c203c3ca340

fixtures/post_entry_stage0_baseline_v1_1.json
aa242801f6abfb7246c72204a7c36dd29e13814fb922ace5bf1f77737fa1ad80

test_post_entry_stage0.py
9060312aa19984327e4874c7a42bb406e7f1191b0ca167167ff41a0d47af04f9
```

`SHA256SUMS.txt` doğal olarak yeni dosyalar eklendiği için güncellenecektir; yukarıdaki korunan dosyaların içerikleri değişmemelidir.

---

# 3. Değişmez kurallar

Aşama 1 boyunca aşağıdaki kurallar kesinlikle korunmalıdır.

## 3.1 Production davranışı değişmeyecek

Aşağıdakilere dokunma:

```text
LONG scanner eligibility
%1 discovery threshold
%1.5 / %2 candidate variants
WATCH / CONFIRMED
lifecycle event logic
legacy score
shadow scores
opportunityType
marketPhase
MFE / MAE
TP/SL
MarketStructureEngine V1.1
API quota / parallelism
historical run behavior
```

## 3.2 Runtime entegrasyonu yok

Bu aşamada:

```python
import post_entry_research
```

`main.py`, `candidate_variants.py`, `mfe_path.py`, `tp_sl.py`, `backtest_lab.py`, `api_quota.py` veya `market_structure/*` içinde **yer almamalıdır**.

Yeni package yalnız unit testlerden ve kendi package dosyalarından kullanılacaktır.

## 3.3 Dosya/network side effect yok

`post_entry_research` import edildiğinde:

- klasör oluşturulmayacak,
- JSON/JSONL yazılmayacak,
- state yazılmayacak,
- API çağrısı yapılmayacak,
- environment mutation yapılmayacak,
- thread/executor başlatılmayacak.

Aşama 1 tamamen pure/domain katmanıdır.

## 3.4 Future leakage yok

Aşama 1 model sözleşmelerinde aşağıdaki tipte alanlar **bulunmayacak**:

```text
futureLabels
remainingLongMfePct
futureLongMaePct
futureShortMfe4h
futureShortMae4h
futureGiveback
minutesUntilPeak
minutesUntilOriginalLongPeak
LONG_EXIT_GOOD
SHORT_CONFIRMED
FLIP_NOW
```

Future label üretimi **Aşama 6** konusudur.

## 3.5 `sourceDirection` semantiği

`sourceDirection`, lifecycle'ı doğuran orijinal aday yönüdür.

Şu anda:

```text
sourceDirection = LONG
```

olacaktır.

İleride post-momentum reversal short araştırılması yapılırken snapshot'ın `sourceDirection` değeri SHORT'a çevrilmeyecektir. Reversal short ayrı future-label/policy katmanında ele alınacaktır.

Schema direction-aware tasarlanmalı; domain utility LONG ve SHORT değerlerini teknik olarak tanıyabilir, fakat default config yalnız LONG lifecycle takibini planlamalıdır.

---

# 4. Eklenecek dosya yapısı

Bu aşamada yalnız aşağıdaki minimal package oluşturulsun:

```text
post_entry_research/
├── __init__.py
├── version.py
├── config.py
├── models.py
└── analysis_contract.py
```

Test ve dokümantasyon:

```text
test_post_entry_stage1.py
fixtures/post_entry_stage1_contract_v1.json
docs/POST_ENTRY_01_Schema_Domain_Models.md
CHANGELOG_POST_ENTRY_STAGE_1.md
IMPLEMENTATION_REPORT_POST_ENTRY_STAGE_1.md
TEST_REPORT_POST_ENTRY_STAGE_1.txt
```

Aşağıdaki dosyalar **henüz eklenmeyecek**:

```text
tracker.py
collector.py
running_state.py
deltas.py
artifacts.py
labels.py
policy_simulator.py
```

Bunlar sonraki aşamalara aittir.

---

# 5. AŞAMA 1.1 — Version contract

## Dosya

```text
post_entry_research/version.py
```

## Zorunlu sabitler

```python
POST_ENTRY_SCHEMA_VERSION = "1.0"
POST_ENTRY_ENGINE_VERSION = "1.0-shadow"
POST_ENTRY_RESEARCH_MODE = "SHADOW"
```

Bu değerler production `MODEL_VERSION` veya mevcut global schema version'ı değiştirmeyecek.

### Yasak

Şunları değiştirme:

```text
main.SCHEMA_VERSION
main.MODEL_VERSION
main.DECISION_MODE
main.build_config_hash()
```

Post-entry version contract kendi namespace'inde yaşayacaktır.

---

# 6. AŞAMA 1.2 — Immutable PostEntryConfig

## Dosya

```text
post_entry_research/config.py
```

Standart library dışında dependency eklenmemeli.

Tercihen:

```python
@dataclass(frozen=True, slots=True)
class PostEntryConfig:
    enabled: bool = True
    interval_minutes: int = 15
    horizon_minutes: int = 240
    include_entry_snapshot: bool = True
    source_directions: tuple[str, ...] = ("LONG",)
```

## Default sözleşme

JSON karşılığı exact olarak şu semantiği taşımalı:

```json
{
  "enabled": true,
  "intervalMinutes": 15,
  "horizonMinutes": 240,
  "includeEntrySnapshot": true,
  "sourceDirections": ["LONG"]
}
```

## Validation

Construction/post-init sırasında en az şunlar doğrulanmalı:

```text
interval_minutes > 0
horizon_minutes > 0
horizon_minutes % interval_minutes == 0
bool değerler int yerine kabul edilmemeli
source_directions boş olmamalı
source_directions duplicate içermemeli
source direction yalnız LONG / SHORT olabilir
```

Örnek invalid config'ler hata üretmeli:

```python
PostEntryConfig(interval_minutes=0)
PostEntryConfig(interval_minutes=-15)
PostEntryConfig(horizon_minutes=0)
PostEntryConfig(interval_minutes=17, horizon_minutes=240)
PostEntryConfig(interval_minutes=True)
PostEntryConfig(source_directions=())
PostEntryConfig(source_directions=("LONG", "LONG"))
PostEntryConfig(source_directions=("SIDEWAYS",))
```

## Serialization

Public method önerisi:

```python
config.to_dict()
```

CamelCase JSON contract üretmeli.

Returned dict caller tarafından mutate edilse bile original config değişmemeli.

---

# 7. Config hash

Aşama 1 kendi bağımsız config hash'ini üretmeli.

Önerilen API:

```python
post_entry_config_hash(config: PostEntryConfig) -> str
```

Kurallar:

```text
SHA-256
canonical JSON
sort_keys=True
compact separators
UTF-8
allow_nan=False
```

Hash yalnız Post-Entry config contract'ını temsil etmeli.

**Bu hash `main.build_config_hash()` içine bu aşamada eklenmeyecek.**

Testler:

1. Aynı config 100 kez aynı hash.
2. Dict insertion order sonucu değiştirmez.
3. `interval_minutes` değişirse hash değişir.
4. `horizon_minutes` değişirse hash değişir.
5. `include_entry_snapshot` değişirse hash değişir.
6. `source_directions` değişirse hash değişir.
7. Hash 64 karakter lowercase hex.

---

# 8. Planned snapshot offsets

Config pure utility sağlamalı.

Önerilen API:

```python
planned_snapshot_offsets_minutes(config) -> tuple[int, ...]
```

Default config için exact sonuç:

```python
(
    0,
    15,
    30,
    45,
    60,
    75,
    90,
    105,
    120,
    135,
    150,
    165,
    180,
    195,
    210,
    225,
    240,
)
```

Yani:

```text
planned snapshot count = 17
first offset = 0
last offset = 240
unique = 17
sorted ascending = true
```

`include_entry_snapshot=False` generic olarak destekleniyorsa default olmayan durumda offsets `15..240` olmalı.

Bu utility scheduler değildir. Yalnız pure plan hesabıdır.

---

# 9. Planned snapshot timestamps

Önerilen API:

```python
planned_snapshot_times_ms(entry_time_ms: int, config) -> tuple[int, ...]
```

Dakika-ms sabiti:

```python
MINUTE_MS = 60_000
```

Default config:

```text
T0
T+15m
...
T+240m
```

üretmeli.

## Validation

`entry_time_ms`:

- `int` olmalı,
- bool olmamalı,
- negatif olmamalı.

Bu aşamada timezone string kullanma. Domain contract UTC epoch millisecond kullanmalı.

---

# 10. AŞAMA 1.3 — Domain model: PostEntryLifecyclePlan

## Dosya

```text
post_entry_research/models.py
```

Tercihen immutable dataclass:

```python
@dataclass(frozen=True, slots=True)
class PostEntryLifecyclePlan:
    lifecycle_id: str
    symbol: str
    source_direction: str
    entry_time_ms: int
    entry_price: float
    end_time_ms: int
    planned_snapshot_count: int
    planned_snapshot_times_ms: tuple[int, ...]
```

## Public builder

Model'i caller'ın elle türetmesi yerine builder kullanılması tercih edilir:

```python
build_lifecycle_plan(
    lifecycle_id,
    symbol,
    source_direction,
    entry_time_ms,
    entry_price,
    config=DEFAULT_POST_ENTRY_CONFIG,
)
```

Builder derived alanları kendisi hesaplamalı:

```text
endTimeMs
plannedSnapshotCount
plannedSnapshotTimesMs
```

Caller bunları verememeli.

## Validation

En az:

```text
lifecycleId non-empty str
symbol non-empty str
sourceDirection LONG veya SHORT
sourceDirection config.source_directions içinde
entryTimeMs valid non-negative integer
entryPrice numeric, finite ve > 0
planned times unique
first planned time contract'a uygun
last planned time = entry + horizon
```

`NaN`, `Infinity`, `-Infinity`, `0`, negative entry price reddedilmeli.

Python'da `bool` numeric subclass olduğu için `True` entry price/time olarak kabul edilmemeli.

## JSON contract

`to_dict()` exact semantic key'leri:

```json
{
  "lifecycleId": "TESTUSDT-1785947400000",
  "symbol": "TESTUSDT",
  "sourceDirection": "LONG",
  "entryTimeMs": 1785947400000,
  "entryPrice": 100.0,
  "endTimeMs": 1785961800000,
  "plannedSnapshotCount": 17,
  "plannedSnapshotTimesMs": []
}
```

Tuple JSON'da list olarak serialize edilmeli.

---

# 11. Aynı symbol, birden fazla lifecycle contract'ı

Bu davranışı daha Stage 1'de domain seviyesinde garanti et.

Örnek:

```text
TESTUSDT lifecycle A @ 16:30
TESTUSDT lifecycle B @ 18:00
```

İki plan:

- ayrı `lifecycleId`,
- ayrı entryTime,
- ayrı planned times,
- ayrı snapshot identity

üretmeli.

Symbol aynı diye lifecycle'lar merge edilmemeli.

Bu ileride Stage 3 tracker için kritik invariant'tır.

---

# 12. AŞAMA 1.4 — Domain model: PostEntrySnapshotIdentity

Ayrı immutable model oluştur.

Önerilen alanlar:

```python
@dataclass(frozen=True, slots=True)
class PostEntrySnapshotIdentity:
    path_snapshot_id: str
    lifecycle_id: str
    symbol: str
    source_direction: str
    entry_time_ms: int
    entry_price: float
    analysis_time_ms: int
    minutes_since_entry: int
    bars_since_entry: int
    is_entry_snapshot: bool
```

JSON contract exact key'leri:

```json
{
  "pathSnapshotId": "TESTUSDT-1785947400000:1785947400000",
  "lifecycleId": "TESTUSDT-1785947400000",
  "symbol": "TESTUSDT",
  "sourceDirection": "LONG",
  "entryTimeMs": 1785947400000,
  "entryPrice": 100.0,
  "analysisTimeMs": 1785947400000,
  "minutesSinceEntry": 0,
  "barsSinceEntry": 0,
  "isEntrySnapshot": true
}
```

---

# 13. Deterministik pathSnapshotId

Exact format:

```text
{lifecycleId}:{analysisTimeMs}
```

Örnek:

```text
TESTUSDT-1785947400000:1785950100000
```

Önerilen pure API:

```python
build_path_snapshot_id(lifecycle_id: str, analysis_time_ms: int) -> str
```

Aynı input her zaman aynı ID.

Aynı symbol/time ama farklı lifecycleId => farklı ID.

Aynı lifecycleId ama farklı analysisTime => farklı ID.

Rastgele UUID kullanma.

---

# 14. Snapshot identity builder

Önerilen API:

```python
build_snapshot_identity(
    plan: PostEntryLifecyclePlan,
    analysis_time_ms: int,
    config=DEFAULT_POST_ENTRY_CONFIG,
) -> PostEntrySnapshotIdentity
```

Bu builder yalnız **planlanmış snapshot time** kabul etmeli.

Örnek:

```text
entry        => minutes=0   bars=0  entry=true
entry + 45m  => minutes=45  bars=3  entry=false
entry + 240m => minutes=240 bars=16 entry=false
```

Şunlar reddedilmeli:

```text
entry - 15m
entry + 7m
entry + 241m
entry + 255m
```

Bu validation ileride accidental scheduler drift'i yakalamaya yardımcı olacaktır.

---

# 15. `barsSinceEntry` semantiği

Default interval 15 dakika olduğu için:

```text
T0      = 0
T+15    = 1
T+30    = 2
...
T+240   = 16
```

`plannedSnapshotCount=17` ile `last barsSinceEntry=16` çelişki değildir; T0 ayrıca snapshot'tır.

Bu semantics test ile dondurulmalı.

---

# 16. Serialization contract

Her public domain model:

```python
.to_dict()
```

sağlamalı.

Kurallar:

- JSON serializable değerler,
- camelCase external key,
- tuple -> list,
- caller dönen dict'i mutate ederse model değişmez,
- `json.dumps(..., allow_nan=False)` başarılı,
- serialization sırasında datetime object üretme,
- entry/time değerleri integer epoch ms kalmalı.

Stage 1'de `to_json()` zorunlu değildir. `to_dict()` yeterlidir.

---

# 17. AŞAMA 1.5 — analysis_contract.py

## Amaç

Live feature path ile future research label'ların ileride karışmasını önleyecek reusable guard primitive'i oluşturmak.

Dosya:

```text
post_entry_research/analysis_contract.py
```

Önerilen sabit:

```python
FORBIDDEN_FUTURE_KEYS = frozenset({...})
```

En az Stage 0'daki future-key ailesini kapsamalı:

```text
postEntryResearch
futureLabels
remainingLongMfePct
remainingLongMfe
futureLongMaePct
futureLongMae
futureShortMfe4h
futureShortMae4h
futureGiveback
futureGivebackFromRunningPeakPct
minutesUntilPeak
minutesUntilOriginalLongPeak
```

Pure recursive utility:

```python
find_forbidden_future_paths(value) -> tuple[str, ...]
```

ve tercihen:

```python
assert_future_safe_live_contract(value) -> None
```

Nested dict/list içinde çalışmalı.

Örnek:

```json
{
  "price": {
    "futureLabels": {}
  }
}
```

şu path'i yakalamalı:

```text
$.price.futureLabels
```

### Çok önemli

Bu aşamada Stage 0 testlerini bu yeni helper'a refactor etme.

`test_post_entry_stage0.py` immutable baseline olarak kalsın.

Yeni helper kendi Stage 1 testlerinde doğrulansın.

---

# 18. Core package dependency rule

Aşağıdaki Stage 1 core dosyaları:

```text
version.py
config.py
models.py
analysis_contract.py
```

şunları import etmemeli:

```text
main
candidate_variants
tp_sl
mfe_path
backtest_lab
api_quota
market_structure
requests
```

İzin verilenler standard library ağırlıklı olmalı:

```text
dataclasses
hashlib
json
math
typing
```

Bu core domain'in scanner'dan bağımsız kalması için önemlidir.

Unit test AST/import inspection ile bunu doğrulayabilir.

---

# 19. __init__.py public API

`post_entry_research/__init__.py` kontrollü public export sunabilir.

Örneğin:

```python
from .version import (
    POST_ENTRY_SCHEMA_VERSION,
    POST_ENTRY_ENGINE_VERSION,
    POST_ENTRY_RESEARCH_MODE,
)
from .config import (
    PostEntryConfig,
    DEFAULT_POST_ENTRY_CONFIG,
    post_entry_config_hash,
    planned_snapshot_offsets_minutes,
    planned_snapshot_times_ms,
)
from .models import (
    PostEntryLifecyclePlan,
    PostEntrySnapshotIdentity,
    build_lifecycle_plan,
    build_path_snapshot_id,
    build_snapshot_identity,
)
```

Import side effect olmayacak.

---

# 20. Contract fixture

Eklenmesi önerilen fixture:

```text
fixtures/post_entry_stage1_contract_v1.json
```

Bu fixture production data değildir.

Deterministik example contract'tır.

Önerilen giriş:

```text
lifecycleId:    TESTUSDT-1785947400000
symbol:         TESTUSDT
sourceDirection: LONG
entryTimeMs:    1785947400000
entryPrice:     100.0
```

Default config ile:

```text
endTimeMs: 1785961800000
snapshot count: 17
```

Fixture şunları içersin:

```text
versions
config
configHash
lifecyclePlan
entrySnapshotIdentity
middleSnapshotIdentity (T+45)
lastSnapshotIdentity (T+240)
```

Bu fixture Aşama 1 contract regression'ını kolaylaştıracaktır.

Test current builder output'u exact fixture ile karşılaştırmalı.

Fixture test sırasında otomatik rewrite edilmemeli.

---

# 21. Örnek snapshot zamanları

Giriş:

```text
entryTimeMs = 1785947400000
```

Default plan:

```text
0    1785947400000
15   1785948300000
30   1785949200000
45   1785950100000
60   1785951000000
75   1785951900000
90   1785952800000
105  1785953700000
120  1785954600000
135  1785955500000
150  1785956400000
165  1785957300000
180  1785958200000
195  1785959100000
210  1785960000000
225  1785960900000
240  1785961800000
```

Bu exact liste test ile doğrulanmalı.

---

# 22. AŞAMA 1.6 — Unit test planı

Yeni dosya:

```text
test_post_entry_stage1.py
```

En az aşağıdaki test aileleri bulunmalı.

## 22.1 Version tests

```text
schemaVersion == 1.0
engineVersion == 1.0-shadow
researchMode == SHADOW
```

## 22.2 Config tests

```text
default config exact
immutable
serialization exact
invalid interval rejected
invalid horizon rejected
non-divisible horizon rejected
bool-as-int rejected
empty directions rejected
duplicate directions rejected
unknown direction rejected
```

## 22.3 Hash tests

```text
deterministic
64-char lowercase hex
config mutation changes hash
insertion order independent
```

## 22.4 Offset/time planning tests

```text
17 default offsets
0..240 exact
unique
sorted
17 exact timestamps
T0 included
T+240 included
```

## 22.5 Lifecycle plan tests

```text
exact end time
exact snapshot count
exact snapshot times
finite positive entry price
invalid input rejected
same symbol multiple lifecycle isolated
```

## 22.6 Snapshot identity tests

```text
T0 identity
T+45 identity
T+240 identity
pathSnapshotId deterministic
barsSinceEntry exact
isEntrySnapshot exact
unplanned timestamp rejected
outside horizon rejected
```

## 22.7 Serialization tests

```text
json.dumps allow_nan=False succeeds
returned dict mutation does not mutate model
tuple serialized as list
```

## 22.8 Future-safety tests

```text
clean contract returns no forbidden path
nested future field is caught
list nested future field is caught
guard is non-vacuous by mutation
```

## 22.9 Dependency tests

Core package files protected modules import etmiyor.

## 22.10 Stage 0 regression test

Aşama 1 targeted suite içinde ayrıca:

```python
build_current_stage0_payload()
verify_stage0_fixture(...)
```

ile Stage 0 semantic hash'in aynı kaldığı explicit doğrulanabilir.

Expected:

```text
dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d
```

---

# 23. AŞAMA 1'de production dosyalarına dokunmama testi

Implementation tamamlandıktan sonra şu protected hashes yeniden hesaplanmalı:

```text
main.py
candidate_variants.py
mfe_path.py
tp_sl.py
backtest_lab.py
stage0_baseline.py
fixtures/post_entry_stage0_baseline_v1_1.json
test_post_entry_stage0.py
```

Stage 0 v1.1 referanslarıyla birebir aynı olmalı.

Bu kontrol implementation report'a yazılmalı.

---

# 24. AŞAMA 1'de YAPILMAYACAKLAR

Bu bölüm kritik.

Aşağıdakilerin hiçbiri Aşama 1 kapsamında değildir:

```text
main.py entegrasyonu
NEW lifecycle olduğunda tracker başlatma
tracker state
resume logic
nextSnapshotTime
ACTIVE / COMPLETED / INCOMPLETE tracker state
historical tail replay
feature collection
API fetch
scanner filter bypass
S/R/FVG hesaplama
marketStructurePath
running MFE/MAE
running peak/giveback
delta feature
future label
short MFE/MAE
TP/SL policy simulator
dynamic exit
LONG→SHORT flip
artifact JSONL yazımı
Backtest Lab modeli
ML / classifier
```

Bunlardan biri eklenirse scope creep kabul edilecektir.

---

# 25. Aşama 1 acceptance criteria

Aşama 1 ancak aşağıdakilerin tamamı sağlanırsa PASS olabilir.

## Mimari

- [ ] `post_entry_research/` core package mevcut.
- [ ] Production scanner package'i import etmiyor.
- [ ] Import side effect yok.
- [ ] Standard library dışında yeni dependency yok.
- [ ] Core domain protected modules'a bağımlı değil.

## Version/config

- [ ] `POST_ENTRY_SCHEMA_VERSION = "1.0"`
- [ ] `POST_ENTRY_ENGINE_VERSION = "1.0-shadow"`
- [ ] `POST_ENTRY_RESEARCH_MODE = "SHADOW"`
- [ ] Default interval 15m.
- [ ] Default horizon 240m.
- [ ] Entry snapshot dahil.
- [ ] Default direction yalnız LONG.
- [ ] Config immutable.
- [ ] Config hash deterministic.

## Planning

- [ ] Default plan 17 snapshot.
- [ ] Exact offsets 0..240 / 15m.
- [ ] Exact end time T0+240m.
- [ ] Duplicate planned time yok.

## Identity

- [ ] Deterministic `pathSnapshotId`.
- [ ] T0 bars=0.
- [ ] T+240 bars=16.
- [ ] Unplanned timestamp rejected.
- [ ] Same symbol multiple lifecycle collision yok.

## Safety

- [ ] Future field modellerde yok.
- [ ] Recursive future guard çalışıyor.
- [ ] Nested mutation yakalanıyor.
- [ ] NaN/Inf price rejected.
- [ ] bool numeric rejected.

## Regression

- [ ] Stage 0 targeted 9/9 PASS.
- [ ] Stage 0 semantic hash unchanged.
- [ ] Stage 0 fixture SHA unchanged.
- [ ] Protected production hashes unchanged.
- [ ] Full project test suite PASS.
- [ ] Python compile PASS.
- [ ] `SHA256SUMS.txt` PASS.

---

# 26. Bana Aşama 1 sonunda gönderilecekler

Aşama 1 kontrolü için ZIP içinde özellikle şu dosyalar bulunmalı:

```text
post_entry_research/__init__.py
post_entry_research/version.py
post_entry_research/config.py
post_entry_research/models.py
post_entry_research/analysis_contract.py

test_post_entry_stage1.py
fixtures/post_entry_stage1_contract_v1.json

docs/POST_ENTRY_01_Schema_Domain_Models.md
CHANGELOG_POST_ENTRY_STAGE_1.md
IMPLEMENTATION_REPORT_POST_ENTRY_STAGE_1.md
TEST_REPORT_POST_ENTRY_STAGE_1.txt
SHA256SUMS.txt
```

Implementation report en az şunları açıkça yazmalı:

```text
1. Değiştirilen/eklenen dosyalar
2. Public class/function listesi
3. Default PostEntryConfig
4. postEntry config hash
5. Planned snapshot count
6. Example lifecycle plan JSON
7. Example T0/T+45/T+240 identity JSON
8. Stage0 semantic hash before/after
9. Protected production SHA before/after
10. Targeted test sonucu
11. Full test sonucu
12. Python compile sonucu
13. SHA256SUMS sonucu
14. Bilinen sınırlamalar
15. Runtime behavior changed? -> NO
```

---

# 27. Aşama 1 review'da özellikle kırılmaya çalışılacak noktalar

Kontrol sırasında özellikle şunlar mutation/sınır testleriyle denenecektir:

```text
interval 0 / negative / bool
horizon non-divisible
NaN / Inf entry price
same symbol duplicate lifecycle
same lifecycle same timestamp deterministic ID
same lifecycle different timestamp unique ID
T+7m snapshot attempt
T+255m snapshot attempt
config dict mutation
serialized dict mutation
nested futureLabels injection
futureShortMfe4h injection
production import isolation
Stage0 hash mutation
```

Bu nedenle yalnız happy-path test yeterli değildir.

---

# 28. Aşama 1'in sonraki aşamalardaki rolü

Aşama 1 sonunda elimizde henüz post-entry data olmayacak.

Ama aşağıdaki contract kilitlenmiş olacak:

```text
LONG lifecycle
     │
     ▼
PostEntryLifecyclePlan
     │
     ├─ T0
     ├─ T+15
     ├─ T+30
     ├─ ...
     └─ T+240
          │
          ▼
PostEntrySnapshotIdentity
```

Sonraki aşamalar bu kimlik contract'ının üzerine kurulacak:

```text
Aşama 2 → Shared Feature Snapshot Core
Aşama 3 → Tracker + Scheduler
Aşama 4 → Full Feature Path Collector
Aşama 5 → Running MFE/MAE + Delta Features
Aşama 6 → Future Research Labels
Aşama 7 → TP/SL / Policy Simulator
Aşama 8 → Post-Entry Analysis Lab
Aşama 9 → End-to-End Regression / Freeze
```

Aşama 1'in görevi bu zincirde **zaman, kimlik, config ve future-safety semantiğini önceden kilitlemektir.**

---

# 29. Final Stage 1 completion statement

Implementation raporunun sonunda aşağıdaki anlamda açık bir sonuç bulunmalıdır:

```text
Post-Entry Stage 1 yalnız schema/config/domain-model katmanı olarak uygulanmıştır.
Legacy LONG scanner, lifecycle, candidate variants, MFE/MAE, TP/SL,
MarketStructure ve backtest davranışı değişmemiştir.
Gerçek post-entry tracking veya feature collection henüz başlatılmamıştır.
Stage 0 v1.1 semantic baseline korunmuştur.
```

Bu şartlar sağlanmadan Aşama 2'ye geçilmemelidir.


---

# Stage 1 Review Hardening — Factory-only Domain Construction

Stage 1 independent review found that immutable dataclasses could still be directly constructed with inconsistent derived fields. Final Stage 1 implementation therefore strengthens the original builder preference into an enforced contract:

```text
PostEntryLifecyclePlan(...)        -> rejected
PostEntrySnapshotIdentity(...)     -> rejected

build_lifecycle_plan(...)         -> valid creation path
build_snapshot_identity(...)      -> valid creation path
```

The models remain public as read-only domain types for type checks and serialization, but normal callers cannot initialize them. Internal construction is private and executes invariant validation before returning an object.

Snapshot defense-in-depth additionally requires:

```text
pathSnapshotId == f"{lifecycleId}:{analysisTimeMs}"
analysisTimeMs >= entryTimeMs
(elapsedMs % 60_000) == 0
minutesSinceEntry == elapsedMs // 60_000
T0 => isEntrySnapshot=true and barsSinceEntry=0
post-entry => isEntrySnapshot=false and barsSinceEntry>0
```

`barsSinceEntry` exact interval arithmetic remains builder-owned because the interval is a `PostEntryConfig` concern. Lifecycle plan derived fields (`endTimeMs`, planned count/times) are also builder-owned and validated for count/order/uniqueness/minute alignment/end-time consistency.
