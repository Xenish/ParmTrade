# ParmTrade — Aşama 1
# Candidate Variant Engine — %1.0 / %1.5 / %2.0 Mutlak 1h Hareket Varyantları

## 0. Amaç

Bu aşamanın amacı mevcut scanner davranışını değiştirmeden, aynı piyasa verisi üzerinde üç ayrı aday-eleme varyantını gerçek lifecycle mantığıyla backtest edilebilir hâle getirmektir.

Test edilecek tek değişken:

```text
priceChange1hPct minimum eşiği
```

Varyantlar:

```text
PRICE_1H_MIN_1_0 → priceChange1hPct >= %1.0
PRICE_1H_MIN_1_5 → priceChange1hPct >= %1.5
PRICE_1H_MIN_2_0 → priceChange1hPct >= %2.0
```

Diğer bütün filtreler ve hesaplamalar aynı kalmalıdır.

Özellikle:

```text
MIN_NORMALIZED_MOVE_ATR = 1.0
MIN_RELATIVE_VOLUME_15M = mevcut değer
MAX_PRICE_CHANGE_1H_PCT = mevcut değer
```

değişmemelidir.

Bu aşama production filtresi seçmez. Amaç üç varyant için doğru ve karşılaştırılabilir ham backtest verisi üretmektir.

---

## 1. Neden ayrı lifecycle gerekli?

Yalnız mevcut 571 lifecycle'ı sonradan:

```python
priceChange1hPct >= 1.5
```

diye CSV üzerinde filtrelemek yeterli değildir.

Örnek:

```text
12:00
priceChange1hPct = %1.2
PRICE_1H_MIN_1_0 → NEW

12:15
priceChange1hPct = %1.7
PRICE_1H_MIN_1_0 → aynı lifecycle devam ediyor
PRICE_1H_MIN_1_5 → ilk kez NEW

12:30
priceChange1hPct = %2.1
PRICE_1H_MIN_2_0 → ilk kez NEW
```

Bu üç varyantın:

```text
firstSeenAt
signalTime
signalPrice
MFE
MAE
outcome
```

değerleri aynı olmak zorunda değildir.

Bu nedenle `%1.5` ve `%2.0` yalnız baseline lifecycle üzerinde etiket olmamalı; kendi bağımsız shadow lifecycle state'lerini üretmelidir.

---

## 2. Kritik invariant'lar

Bu aşamada aşağıdakiler değişmemelidir:

- LIVE scanner'ın aktif filtresi `%1.0` kalır.
- Legacy matched result listesi değişmez.
- Legacy WATCH / CONFIRMED değişmez.
- Legacy score değişmez.
- Dört shadow score değişmez.
- Opportunity type değişmez.
- Market phase değişmez.
- Mevcut lifecycle history değişmez.
- Mevcut snapshot outcome değişmez.
- Mevcut TP/SL sonuçları değişmez.
- API istekleri üç katına çıkmamalıdır.
- Aynı Binance verisi varyantlar arasında yeniden kullanılmalıdır.
- Look-ahead oluşmamalıdır.
- `dataQuality = PARTIAL` varyant lifecycle'ını yanlışlıkla expire etmemelidir.
- Checkpoint/resume deterministik kalmalıdır.
- Eski artifact'ler okunabilir kalmalıdır.

Yeni varyant sistemi tamamen additive/shadow olmalıdır.

---

## 3. Varyant tanımı

Tek yerde açık sabit:

```python
CANDIDATE_VARIANTS = {
    "PRICE_1H_MIN_1_0": {
        "minPriceChange1hPct": 1.0,
        "role": "BASELINE",
    },
    "PRICE_1H_MIN_1_5": {
        "minPriceChange1hPct": 1.5,
        "role": "SHADOW",
    },
    "PRICE_1H_MIN_2_0": {
        "minPriceChange1hPct": 2.0,
        "role": "SHADOW",
    },
}
```

Versiyon:

```python
CANDIDATE_VARIANT_ENGINE_VERSION = "1.0"
```

Bu eşikler farklı yerlerde hard-code edilmemelidir.

---

## 4. Analiz pipeline'ı

### 4.1 Baseline prefilter korunacak

Scanner mevcut davranış gereği:

```text
priceChange1hPct < %1
```

adaylarını erken eleyebilir.

Bu değişmemelidir.

Çünkü `%1.5` ve `%2.0`, `%1.0` baseline'ın strict subset'idir.

Akış:

```text
Aktif sembol evreni
    ↓
24h hacim
    ↓
priceChange1h >= %1.0
    ↓
mevcut diğer bütün analizler
    ↓
COMMON_MATCH
    ↓
Candidate Variant Engine
    ├── >= %1.0 ?
    ├── >= %1.5 ?
    └── >= %2.0 ?
```

Yani üç varyant için futures/spot/OI/funding çağrıları yeniden yapılmamalıdır.

### 4.2 Ortak match tanımı

Bir sembol önce mevcut scanner'ın bütün ortak uygunluk şartlarını geçmelidir.

Örneğin:

```text
minimum volume
price <= max upper limit
RVOL
normalizedMove
hourly data
OI alignment
diğer mevcut ortak filtreler
```

Varyant motoru yalnız bu ortak analiz tamamlandıktan sonra `priceChange1hPct` minimumunu yeniden değerlendirir.

Bu sayede karşılaştırılan tek ana fark minimum mutlak 1h harekettir.

---

## 5. Pure eligibility fonksiyonu

Önerilen:

```python
def evaluate_candidate_variants(item):
    ...
```

Girdi:

```text
tek bir fully analyzed matched snapshot
```

Çıktı:

```json
{
  "PRICE_1H_MIN_1_0": {
    "eligible": true,
    "minPriceChange1hPct": 1.0,
    "actualPriceChange1hPct": 1.74
  },
  "PRICE_1H_MIN_1_5": {
    "eligible": true,
    "minPriceChange1hPct": 1.5,
    "actualPriceChange1hPct": 1.74
  },
  "PRICE_1H_MIN_2_0": {
    "eligible": false,
    "minPriceChange1hPct": 2.0,
    "actualPriceChange1hPct": 1.74,
    "rejectionReason": "PRICE_CHANGE_BELOW_VARIANT_MIN"
  }
}
```

Kurallar:

- Fonksiyon API çağrısı yapmamalı.
- Fonksiyon state değiştirmemeli.
- Yalnız mevcut snapshot feature'larını kullanmalı.
- `priceChange1hPct == threshold` kabul edilmelidir.
- Float karşılaştırması açık ve deterministik olmalıdır.

---

## 6. Snapshot'a additive alan

Mevcut matched result içine:

```json
{
  "candidateVariantEligibility": {
    "PRICE_1H_MIN_1_0": true,
    "PRICE_1H_MIN_1_5": true,
    "PRICE_1H_MIN_2_0": false
  },
  "candidateVariantEngineVersion": "1.0"
}
```

eklenebilir.

Bu alan legacy result sırasını veya status'u değiştirmemelidir.

---

## 7. Varyant lifecycle state

Her varyant kendi state'ine sahip olmalıdır.

Önerilen çalışma alanı:

```text
candidate_variants/
├── manifest.json
├── timeline.jsonl
├── PRICE_1H_MIN_1_0/
│   └── lifecycle_history.json
├── PRICE_1H_MIN_1_5/
│   └── lifecycle_history.json
└── PRICE_1H_MIN_2_0/
    └── lifecycle_history.json
```

İstenirse state checkpoint ayrıca tutulabilir:

```text
checkpoint/candidate_variant_state.json
```

### 7.1 Variant lifecycle ID

Deterministik olmalıdır.

Örnek:

```text
PRICE_1H_MIN_1_5:BTCUSDT:1786000000000
```

veya eşdeğer deterministik yapı.

ID en az:

```text
variantId
symbol
variant first eligible signal time
```

içermelidir.

### 7.2 Variant signalPrice

Varyantın kendi ilk eligible snapshot'ındaki:

```text
analysisPrice
```

olmalıdır.

Baseline lifecycle'ın eski signalPrice'ı kopyalanmamalıdır.

### 7.3 Variant firstSeenAt

İlk kez o varyantın koşullarını geçtiği zamandır.

### 7.4 Variant lifecycle continuation

Mevcut legacy continuity/grace politikası mümkün olduğunca aynı pure mantıkla yeniden kullanılmalıdır.

Ancak state ayrıdır.

Örnek:

```text
Baseline hâlâ ACTIVE
Variant 2.0 EXPIRED
```

olabilmelidir.

### 7.5 PARTIAL veri

Mevcut güvenlik mantığı korunmalı:

- PARTIAL snapshot yeni variant lifecycle üretmemeli veya eligibility belirsizse açıkça `UNCERTAIN` olmalı.
- PARTIAL yüzünden aktif variant lifecycle yanlışlıkla EXPIRED olmamalı.
- Önceki stabil variant state korunmalıdır.

---

## 8. Baseline lineage

Daha sonraki aday-eleme analizinin doğru yapılabilmesi için `%1.5` ve `%2.0` lifecycle'ları baseline `%1.0` lifecycle ile ilişkilendirilmelidir.

Her shadow lifecycle:

```json
{
  "variantId": "PRICE_1H_MIN_1_5",
  "parentBaselineVariantLifecycleId": "PRICE_1H_MIN_1_0:BTCUSDT:...",
  "entryDelayFromBaselineMinutes": 15
}
```

taşımalıdır.

Neden?

Bir baseline lifecycle:

```text
12:00 → %1.2
```

ile başlar ve:

```text
12:15 → %1.7
```

olursa `%1.5` varyantı bu fırsatı tamamen elemiş değildir; **15 dakika gecikmeli kabul etmiştir**.

Sonraki analiz şu üç durumu ayırabilmelidir:

```text
RETAINED_SAME_TIME
RETAINED_DELAYED
FULLY_EXCLUDED
```

Bu ayrım zorunludur.

---

## 9. Variant initial snapshot

Her variant lifecycle içinde en az:

```json
{
  "initialSnapshot": {
    "priceChange1hPct": 1.74,
    "normalizedMove1h": 1.28,
    "relativeVolume15m": 2.2,
    "emaDistanceAtr": 1.5,
    "openInterestChange1hPct": 0.8,
    "spotConfirmation": "MODERATE",
    "score": 44,
    "scores": {},
    "setupType": "...",
    "opportunityType": "...",
    "dataQuality": "COMPLETE"
  }
}
```

saklanmalıdır.

Aşama 2'de subgroup analizi için raw initial features gereklidir.

---

## 10. Variant outcome ve excursion

Her variant lifecycle kendi giriş fiyatından outcome üretmelidir.

Aynı mevcut horizonlar:

```text
15m
30m
1h
2h
4h
```

ve excursion:

```text
1h MFE/MAE
4h MFE/MAE
```

hesaplanmalıdır.

Önemli:

```text
Variant 1.5 signalPrice
!=
Baseline signalPrice
```

olabileceği için baseline MFE/MAE kopyalanmamalıdır.

Mevcut candle reuse yapılabilir.

Aynı sembol/zaman için outcome mumları bir kere çekilip üç variant lifecycle'a uygulanabilir.

Yeni ağ istekleri minimumda tutulmalıdır.

---

## 11. Variant timeline

Tek bir additive dosya:

```text
candidate_variants/timeline.jsonl
```

Her point:

```json
{
  "effectiveTimeUtc": "...",
  "variants": {
    "PRICE_1H_MIN_1_0": {
      "eligibleSnapshotCount": 8,
      "new": 3,
      "updated": 2,
      "expired": 1,
      "activeLifecycleCount": 7,
      "symbols": []
    },
    "PRICE_1H_MIN_1_5": {},
    "PRICE_1H_MIN_2_0": {}
  }
}
```

Tam matched result'ların üç kez kopyalanması zorunlu değildir.

---

## 12. Manifest

```json
{
  "candidateVariantEngineVersion": "1.0",
  "variants": [
    {
      "id": "PRICE_1H_MIN_1_0",
      "role": "BASELINE",
      "minPriceChange1hPct": 1.0
    },
    {
      "id": "PRICE_1H_MIN_1_5",
      "role": "SHADOW",
      "minPriceChange1hPct": 1.5
    },
    {
      "id": "PRICE_1H_MIN_2_0",
      "role": "SHADOW",
      "minPriceChange1hPct": 2.0
    }
  ],
  "commonFilterReference": "...",
  "variantConfigHash": "..."
}
```

Hash'e variant eşikleri girmeli.

Worker sayısı gibi operasyonel ayarlar girmemelidir.

---

## 13. Backtest summary additive alanları

Top-level legacy summary bozulmadan:

```json
{
  "candidateVariantSummary": {
    "PRICE_1H_MIN_1_0": {
      "snapshotHitCount": 0,
      "uniqueLifecycleCount": 0,
      "completed4hLifecycleCount": 0
    },
    "PRICE_1H_MIN_1_5": {},
    "PRICE_1H_MIN_2_0": {}
  }
}
```

eklenmelidir.

---

## 14. Performans gereksinimleri

Bu aşama API maliyetini üç katına çıkarmamalıdır.

Kabul edilen yaklaşım:

```text
Raw market data → bir kez
Feature calculation → mümkün olduğunca bir kez
Variant eligibility → pure/in-memory
Variant lifecycle state → ayrı
Outcome candle fetch → sembol/zaman bazında reuse
```

Raporda:

```text
variantEngineAdditionalHttpRequests
```

sayısı ayrıca gösterilebilir.

İdeal:

```text
0 veya yalnız outcome reuse mimarisinin zorunlu minimal ekleri
```

---

## 15. Testler

En az aşağıdaki testler eklenmelidir.

### Eligibility

1. `%0.99` → üç varyant false.
2. `%1.00` → yalnız 1.0 true.
3. `%1.49` → yalnız 1.0 true.
4. `%1.50` → 1.0 ve 1.5 true.
5. `%1.99` → 1.0 ve 1.5 true.
6. `%2.00` → üçü true.
7. `%9` → üçü true, mevcut max filter ayrıca korunur.

### Lifecycle

8. Baseline 12:00'da NEW, 1.5 12:15'te NEW olabilir.
9. 1.5'in signalPrice'ı 12:15 analysisPrice olur.
10. 2.0 daha sonra ayrı NEW olabilir.
11. Her variant kendi EXPIRED davranışına sahiptir.
12. Variant ID deterministiktir.
13. Resume duplicate lifecycle üretmez.
14. Rebuild aynı ID'leri üretir.
15. Parent baseline lineage doğrudur.
16. Entry delay doğru hesaplanır.
17. PARTIAL yanlış expire üretmez.

### Outcome

18. Her variant'ın 4h MFE'si kendi signalPrice'ından hesaplanır.
19. Aynı sembolün farklı variant girişleri farklı MFE üretebilir.
20. 15m/30m/1h/2h/4h sonuçları kendi giriş zamanına göre due olur.
21. Outcome candle reuse sonucu değiştirmez.

### Regression

22. Legacy matched symbol listesi değişmez.
23. Legacy lifecycle count değişmez.
24. Legacy score/status değişmez.
25. Legacy artifact yeni additive alanlar dışında eşdeğerdir.
26. LIVE davranışı değişmez.
27. Mevcut bütün testler geçer.

---

## 16. Kabul kriterleri

Aşama 1 tamamlanmış sayılabilmesi için:

1. Üç varyant aynı run'da üretilmeli.
2. Üç varyant kendi lifecycle'ını taşımalı.
3. `%1.5/%2.0` giriş zamanı baseline'dan bağımsız olmalı.
4. Variant MFE/MAE kendi signalPrice'ından hesaplanmalı.
5. Parent baseline lineage bulunmalı.
6. API çağrıları üç katına çıkmamalı.
7. Legacy davranış birebir korunmalı.
8. Resume/idempotence geçmeli.
9. Bütün testler geçmeli.

---

## 17. Bu aşamada yapılmayacaklar

Şunları ekleme:

- Hangi threshold'un daha iyi olduğuna karar verme.
- MFE başarı oranına göre production filter değiştirme.
- EMA hard filter.
- OI hard filter.
- RVOL threshold değişikliği.
- Spot zorunluluğu.
- Skor threshold değişikliği.
- Dynamic TP.
- Trailing stop.
- timeToMfe analizi.
- MFE path optimizasyonu.

Bunlar sonraki aşamalardadır.

---

## 18. Aşama sonunda Codex raporu

Codex şunları açıkça raporlamalı:

```text
Değiştirilen dosyalar
Eklenen fonksiyonlar
Variant state mimarisi
Variant ID formatı
Variant artifact yolları
Yeni JSON alanları
Legacy regression sonucu
API request farkı
Toplam test
Geçen test
Bilinen sınırlamalar
```

---

## 19. Kontrol için ChatGPT'ye gönderilecekler

Aşama tamamlandıktan sonra bana:

```text
main.py
test_main.py
candidate variant için eklenen yeni .py modülleri
kısa bir 1–2 saatlik test run ZIP'i
Codex aşama raporu
```

gönder.

Uzun backtest'e Aşama 1 kontrol edilmeden geçme.
