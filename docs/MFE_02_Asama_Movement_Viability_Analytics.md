# ParmTrade — Aşama 2
# Movement Viability Analytics — MFE Odaklı Aday Eleme Laboratuvarı

## 0. Ön koşul

Bu aşamaya yalnız Aşama 1 tamamlanıp kontrol edildikten sonra geçilmelidir.

Girdi olarak Aşama 1'in ürettiği üç gerçek variant lifecycle kullanılacaktır:

```text
PRICE_1H_MIN_1_0
PRICE_1H_MIN_1_5
PRICE_1H_MIN_2_0
```

Bu aşama scanner kararını değiştirmez.

Amaç:

> Hangi minimum 1h fiyat hareketi eşiği düşük hareket potansiyelli adayları en verimli biçimde eliyor?

sorusunu ölçmektir.

---

## 1. Ana hedef değişkeni

Primary movement viability hedefi:

```text
4h MFE >= %1
```

Başarısız aday:

```text
4h MFE < %1
```

Başarılı aday:

```text
4h MFE >= %1
```

Bu yalnız hareket üretme kapasitesidir.

Şu an:

```text
kârlı işlem
başarılı exit
iyi TP
```

anlamına gelmez.

---

## 2. Secondary MFE hedefleri

Her variant için ayrıca:

```text
MFE >= %2
MFE >= %3
MFE >= %5
```

hesaplanmalıdır.

Ana rapor:

```text
MFE >= %1
```

üzerinden candidate elimination performansını değerlendirecek.

`%3` ve `%5`, daha güçlü continuation potansiyelini gösterecek secondary KPI'lardır.

---

## 3. Analiz evreni

Ana evren:

```text
completed 4h variant lifecycle
```

olmalıdır.

Pending:

```text
4h MFE
4h MAE
```

kayıtları ana oranlara karıştırılmamalıdır.

Her raporda:

```text
totalLifecycle
completed4hLifecycle
pending4hLifecycle
uniqueSymbol
uniqueLocalTradingDay
```

ayrı verilmelidir.

---

## 4. Temel variant karşılaştırması

Ana çıktı tablosu:

| Variant | N | MFE>=1 | MFE>=2 | MFE>=3 | MFE>=5 | Mean MFE | Median MFE |
|---|---:|---:|---:|---:|---:|---:|---:|

Ayrıca:

```text
mean MAE
median MAE
MAE <= -%3
MAE <= -%5
MAE <= -%10
mean 4h close return
median 4h close return
```

secondary kolonları bulunmalıdır.

4h kapanış candidate viability için ana optimizasyon hedefi olmamalıdır.

---

## 5. Baseline lineage analizi

Aşama 1'de `%1.5` ve `%2.0` lifecycle'ları baseline lifecycle'a bağlandı.

Bu alan kullanılmalıdır:

```text
parentBaselineVariantLifecycleId
```

Her baseline lifecycle için shadow variant durumu:

```text
RETAINED_SAME_TIME
RETAINED_DELAYED
FULLY_EXCLUDED
```

olarak sınıflandırılmalıdır.

### 5.1 RETAINED_SAME_TIME

Shadow variant:

```text
baseline ile aynı effective time'da
```

başladı.

### 5.2 RETAINED_DELAYED

Shadow variant aynı baseline episode içinde daha sonra başladı.

Ek alan:

```text
entryDelayMinutes
```

### 5.3 FULLY_EXCLUDED

Baseline lifecycle boyunca shadow variant hiç eligible olmadı.

---

## 6. Failure capture

Baseline `%1.0` lifecycle'larında:

```text
baseline4hMfePct < 1
```

olanlar baseline failure'dır.

Bir shadow variant bu baseline lifecycle'ı tamamen dışarıda bıraktıysa:

```text
capturedFailure = true
```

Tanım:

```python
failureCapturePct =
    fullyExcludedBaselineFailures
    / totalBaselineFailures
    * 100
```

Önemli:

`RETAINED_DELAYED` failure capture olarak sayılmamalıdır.

Çünkü fırsat tamamen elenmemiş, yalnız daha geç kabul edilmiştir.

---

## 7. Success sacrifice

Baseline'da:

```text
baseline4hMfePct >= 1
```

olanlar baseline success'tir.

Shadow variant bunu tamamen dışarıda bıraktıysa:

```text
sacrificedSuccess = true
```

Tanım:

```python
successSacrificePct =
    fullyExcludedBaselineSuccesses
    / totalBaselineSuccesses
    * 100
```

Delayed entry success sacrifice sayılmamalıdır.

Bunun için ayrı:

```text
delayedSuccessCount
```

raporlanmalıdır.

---

## 8. Entry delay analizi

Her shadow variant için:

```text
sameTimeEntryCount
delayedEntryCount
fullyExcludedCount
```

verilmelidir.

Delayed için:

```text
meanEntryDelayMinutes
medianEntryDelayMinutes
p75EntryDelayMinutes
maxEntryDelayMinutes
```

hesaplanmalıdır.

Ayrıca delay bucket:

```text
15m
30m
45m
60m+
```

üretilmelidir.

Bu çok önemlidir.

Çünkü `%1.5` eşiği bir fırsatı "kaybetmek" yerine yalnız 15 dakika geç yakalıyorsa, aday eleme trade-off'u düşündüğümüzden daha iyi olabilir.

---

## 9. Variant kendi girişinden MFE

Shadow variant'ın gerçek performansı baseline MFE ile ölçülmemelidir.

Her variant için:

```text
variantEntryMfe4h
variantEntryMae4h
```

kendi signalPrice'ından kullanılmalıdır.

Aynı baseline episode için rapor:

```json
{
  "baselineLifecycleId": "...",
  "baselineMfe4hPct": 4.2,
  "PRICE_1H_MIN_1_5": {
    "status": "RETAINED_DELAYED",
    "entryDelayMinutes": 15,
    "variantMfe4hPct": 3.1,
    "variantMae4hPct": -1.4
  }
}
```

olabilmelidir.

---

## 10. Candidate efficiency

Yalnız raporlama metriği:

```python
candidateEfficiencyPctPoints =
    failureCapturePct
    - successSacrificePct
```

Bu production score değildir.

Bu metrik tek başına threshold seçmemelidir.

Yanında mutlaka:

```text
variant own MFE
variant own MAE
trade count
day stability
```

gösterilmelidir.

---

## 11. Risk / movement ayrımı

Aday-eleme başarısı ile risk ayrı raporlanmalıdır.

Örneğin:

```text
%2 threshold
→ MFE>=1 daha yüksek
→ fakat MAE daha ağır
```

olabilir.

Bu nedenle her variant için:

```text
MFE success
```

ve:

```text
tail risk
```

iki ayrı bölüm olmalıdır.

### Tail risk metrikleri

```text
MAE <= -%3
MAE <= -%5
MAE <= -%10
worst MAE
p10 MAE
median MAE
mean MAE
```

---

## 12. MFE / MAE denge metrikleri

En az iki metrik:

```text
meanMfeToAbsMeanMae
medianTradeMfeMaeRatio
```

Örnek:

```python
meanMfeToAbsMeanMae =
    mean(MFE) / abs(mean(MAE))
```

Trade-level ratio için sıfıra bölünme açık ele alınmalıdır.

Örnek:

```python
tradeRatio = mfePct / max(abs(maePct), 0.01)
```

Bu yalnız diagnostik metriktir.

Threshold seçiminde tek başına kullanılmamalıdır.

---

## 13. Gün bazlı robustness

Timezone:

```text
Europe/Istanbul
```

Her variant için local trading day tablosu:

| Day | Variant | N | MFE>=1 | MFE>=3 | Mean MFE | Median MFE | Mean MAE |
|---|---|---:|---:|---:|---:|---:|---:|

Ayrıca:

```text
variant beats baseline MFE>=1 rate?
variant beats baseline mean MFE?
variant has worse MAE?
```

flag'leri üretilebilir.

Tek gün sonucu aggregate'i gizlememelidir.

---

## 14. Sembol yoğunlaşması

Her variant için:

```text
uniqueSymbolCount
repeatedSymbolRatio
topSymbolLifecycleSharePct
top3SymbolLifecycleSharePct
topSymbolMfeContributionPct
```

gösterilmelidir.

MFE katkısı tek sembole aşırı bağımlıysa uyarı:

```text
CONCENTRATION_WARNING
```

üretilmelidir.

Ancak otomatik threshold reddi değildir.

---

## 15. OI subgroup analizi

OI candidate filter yapılmayacak.

Yalnız subgroup:

```text
OI < 0
0 <= OI < 1
1 <= OI < 3
3 <= OI < 5
OI >= 5
```

Her variant için:

```text
N
MFE>=1
MFE>=3
Mean MFE
Median MFE
Mean MAE
MAE<=-5
MAE<=-10
```

raporlanmalıdır.

Amaç:

> Yüksek OI movement viability artırırken ne kadar tail risk ekliyor?

sorusunu ölçmektir.

Bu aşamada OI hard filter yapılmayacaktır.

---

## 16. Secondary diagnostic gruplar

Analizde güçlü candidate filter kanıtı çıkmayan feature'lar yalnız diagnostic olarak gruplanabilir:

```text
EMA distance bucket
RVOL bucket
taker buy share bucket
spot confirmation
setup type
opportunity type
legacy score bucket
shadow score bucket
signal sequence
```

Bu gruplar nedeniyle yeni variant oluşturulmayacaktır.

Ama sonraki araştırma için rapora eklenebilir.

---

## 17. Önerilen bucket'lar

### EMA distance

```text
< 1 ATR
1–2 ATR
2–2.5 ATR
2.5–4 ATR
4+ ATR
```

### RVOL

```text
1.5–2
2–3
3–5
5+
```

### Taker buy 1h

```text
<48
48–52
52–57
57–62
62+
```

### OI

Yukarıdaki OI bucket'ları.

Bu bucket'lar yalnız analiz içindir.

---

## 18. Ana artifact'ler

Önerilen klasör:

```text
movement_viability/
├── manifest.json
├── variant_summary.json
├── variant_comparison.csv
├── baseline_lineage.csv
├── entry_delay_report.json
├── failure_capture_report.json
├── success_sacrifice_report.json
├── tail_risk_report.json
├── daily_robustness.csv
├── symbol_concentration.csv
├── oi_subgroups.csv
└── diagnostic_buckets/
    ├── ema.csv
    ├── rvol.csv
    ├── taker.csv
    ├── spot.csv
    ├── setup.csv
    └── scores.csv
```

---

## 19. variant_summary.json

Örnek:

```json
{
  "PRICE_1H_MIN_1_5": {
    "completedLifecycleCount": 0,
    "uniqueSymbolCount": 0,
    "uniqueDayCount": 0,
    "mfe1HitRatePct": 0,
    "mfe2HitRatePct": 0,
    "mfe3HitRatePct": 0,
    "mfe5HitRatePct": 0,
    "meanMfePct": 0,
    "medianMfePct": 0,
    "meanMaePct": 0,
    "medianMaePct": 0,
    "mae5RatePct": 0,
    "mae10RatePct": 0,
    "failureCapturePct": 0,
    "successSacrificePct": 0,
    "candidateEfficiencyPctPoints": 0,
    "sameTimeEntryCount": 0,
    "delayedEntryCount": 0,
    "fullyExcludedCount": 0
  }
}
```

---

## 20. Threshold seçimi bu aşamada otomatik yapılmayacak

Laboratuvar:

```text
BEST_VARIANT = ...
```

diye production önerisi yazmamalıdır.

Yalnız:

```text
comparativeResult
```

üretmelidir.

Örneğin:

```text
1.5 → daha dengeli
2.0 → daha agresif
```

gibi insan tarafından yorumlanabilir veriler sunmalıdır.

---

## 21. Testler

### MFE classification

1. MFE `%0.99` failure.
2. MFE `%1.00` success.
3. MFE `%2.99` MFE3 false.
4. MFE `%3.00` MFE3 true.
5. Pending kayıt oranlara girmez.

### Lineage

6. Same-time child doğru sınıflanır.
7. 15m delayed doğru sınıflanır.
8. Hiç child yoksa fully excluded.
9. Delayed failure "captured failure" sayılmaz.
10. Delayed success "sacrificed success" sayılmaz.

### Capture/sacrifice

11. Failure capture formülü fixture ile doğru.
12. Success sacrifice doğru.
13. Candidate efficiency doğru.

### Variant metrics

14. Variant MFE kendi signalPrice'ından gelir.
15. Baseline MFE yanlışlıkla child performance olarak kullanılmaz.
16. MAE rate hesapları doğru.
17. MFE/MAE ratio zero MAE'de hata vermez.

### Day/symbol

18. Europe/Istanbul local day doğru.
19. Unique symbol count doğru.
20. Symbol concentration doğru.
21. Aynı gün iki kez sayılmaz.

### Regression

22. Analiz kaynak artifact'i değiştirmez.
23. Variant lifecycle değiştirmez.
24. Legacy scanner değiştirmez.
25. Tüm mevcut testler geçer.

---

## 22. Kabul kriterleri

Aşama 2 sonunda:

1. Üç variant'ın gerçek lifecycle performansı karşılaştırılmalı.
2. MFE>=1/2/3/5 bulunmalı.
3. Failure capture ve success sacrifice lineage-aware hesaplanmalı.
4. Delayed entry ayrı görünmeli.
5. MAE/tail risk görünmeli.
6. OI subgroup analiz edilmeli fakat filter olmamalı.
7. Gün ve sembol robustness raporlanmalı.
8. Otomatik threshold seçilmemeli.
9. Bütün testler geçmeli.

---

## 23. Bu aşamada yapılmayacaklar

- Dynamic TP.
- Trailing stop.
- MFE zamanı.
- Giveback exit.
- MFE path kullanarak threshold optimize etme.
- Production threshold değiştirme.
- OI hard filter.
- EMA hard filter.
- Yeni score formülü.

---

## 24. Aşama sonunda Codex raporu

Codex şunları yazmalı:

```text
Eklenen analiz modülleri
Okunan artifact'ler
Üretilen artifact'ler
Metric formülleri
Pending veri politikası
Lineage mantığı
Local day mantığı
Toplam test
Geçen test
Bilinen sınırlamalar
```

---

## 25. Kontrol için ChatGPT'ye gönderilecekler

Bana:

```text
Aşama 2'de değişen/eklenen .py dosyaları
test dosyaları
movement_viability klasörü
Aşama 1 kısa run artifact'i üzerinde üretilmiş analiz ZIP'i
Codex raporu
```

gönder.

Aşama 2 doğrulanmadan Aşama 3'e geçme.
