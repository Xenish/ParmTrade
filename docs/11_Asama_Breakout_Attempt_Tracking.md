# Aşama 11 — Breakout Attempt Tracking ve Initial/Latest Breakout

## Amaç

Tek bir `breakoutLevel` yerine, lifecycle boyunca oluşan breakout denemelerini kaydetmek ve:

```text
İlk breakout hâlâ geçerli
Yeni lokal breakout başarısız
```

durumlarını birbirinden ayırmaktır.

Bu aşama shadow/additive çalışmalı; mevcut score ve WATCH/CONFIRMED sonucu değişmemelidir.

## Kapsam dışı

- Dört skor
- Opportunity type
- Market phase
- Yeni decision rule
- TP/SL
- Persistent cache

## 1. Yeni saf analiz fonksiyonu

Önerilen:

```python
def detect_breakout_attempts(closed_15m):
    ...
```

Her attempt için:

```json
{
  "attemptId": "1785947400000-0.1603",
  "level": 0.1603,
  "breakoutCandleOpenTime": 1785947400000,
  "breakoutCandleCloseTime": 1785948299999,
  "status": "HOLDING",
  "barsSinceBreakout": 2,
  "firstFailureTime": null,
  "retestCount": 1
}
```

Desteklenen status'lar:

```text
HOLDING
FAILED
```

İlk sürümde gereksiz status çoğaltma.

`attemptId` deterministik olmalı; resume ve ikinci rebuild aynı ID'yi üretmeli.

## 2. Mevcut `calculate_breakout()` uyumluluğu

Mevcut fonksiyon kaldırılmamalı.

Yeni attempt verisinden eski tuple türetilmeli:

```python
level, holding, bars_since, freshness, score
```

Mevcut bütün breakout fixture'larında eski çıktı birebir korunmalı.

## 3. Snapshot alanları

Matched result içine additive alanlar:

```json
{
  "breakoutAttempts": [],
  "initialVisibleBreakoutAttempt": {},
  "latestBreakoutAttempt": {},
  "initialBreakoutLevel": 0.1603,
  "latestBreakoutLevel": 0.1638,
  "initialSetupHolding": true,
  "latestBreakoutAttemptHolding": false,
  "breakoutAttemptCount": 2,
  "retestCount": 1
}
```

`initialVisibleBreakoutAttempt`, o snapshot penceresinde görülen ilk attempt'tir; lifecycle immutable initial attempt ile karıştırılmamalıdır.

## 4. Lifecycle sözleşmesi

Lifecycle NEW olduğunda:

```json
{
  "initialBreakoutAttempt": {},
  "latestBreakoutAttempt": {},
  "breakoutAttemptHistory": []
}
```

- `initialBreakoutAttempt` lifecycle boyunca değişmez.
- `latestBreakoutAttempt` yeni attempt geldikçe güncellenir.
- `breakoutAttemptHistory` aynı attempt'i iki kez eklemez.
- Attempt geçmişi resume/rebuild sonrası aynı kalır.

Convenience alanları:

```text
initialBreakoutLevel
latestBreakoutLevel
breakoutAttemptCount
retestCount
```

history'den türetilebilir.

## 5. Failure semantiği

Son lokal attempt FAILED olduğunda:

- Initial attempt hâlâ HOLDING ise bütün setup FAILED sayılmamalı.
- Legacy `breakoutFreshness` ve legacy kararlar bu aşamada değiştirilmemeli.
- Yalnız yeni additive alanlar gerçek ayrımı göstermeli.

## 6. PARTIAL veri politikası

`dataQuality = PARTIAL` olduğunda:

- Lifecycle breakout history değiştirilmemeli.
- Yeni attempt oluşturulmamalı.
- Mevcut latest attempt FAILED yapılmamalı.
- Raw snapshot kendi hesaplanan alanlarını taşıyabilir fakat lifecycle state korunmalı.

## 7. Testler

En az:

1. Tek fresh breakout bir attempt üretir.
2. İkinci lokal breakout ikinci attempt üretir.
3. İlk attempt holding, ikinci attempt failed senaryosu doğru ayrılır.
4. `calculate_breakout()` eski fixture sonuçlarını korur.
5. `initialBreakoutAttempt` immutable kalır.
6. `latestBreakoutAttempt` güncellenir.
7. Attempt ID deterministiktir.
8. İkinci rebuild duplicate attempt üretmez.
9. Resume duplicate attempt üretmez.
10. PARTIAL veri history'yi değiştirmez.
11. Legacy score/status/sort değişmez.
12. Batch ve single historical aynı snapshot alanlarını üretir.
13. Tüm mevcut testler geçer.

## Kabul kriteri

Yeni breakout attempt alanları doğru olmalı; legacy scanner sonucu birebir korunmalıdır.

---

## Observation-window lifecycle düzeltmesi

Detector yalnız son 8 mumdaki breakout origin'lerini bulmaya devam eder. Lifecycle takibi ise
mevcut 15 dakikalık veriden üretilen compact `breakoutObservationWindow` alanını kullanır.

Snapshot alanı:

```json
{
  "breakoutObservationWindow": [
    {
      "openTime": 1785947400000,
      "closeTime": 1785948299999,
      "low": 0.1598,
      "close": 0.1605
    }
  ]
}
```

Lifecycle alanları:

```text
lastBreakoutObservationCloseTime
breakoutTrackingQuality
breakoutObservationGapDetected
```

Tracking quality değerleri:

```text
COMPLETE
GAP
UNKNOWN_LEGACY
```

COMPLETE snapshot'ta yalnız cursor sonrasındaki mumlar kronolojik işlenir. Bir HOLDING attempt
seviyenin altında veya üzerinde eşit kapanış görürse FAILED olur. Seviye intrabar test edilip mum
üzerinde kapanırsa retest close time dedupe edilerek kaydedilir. PARTIAL snapshot cursor veya
history'yi değiştirmez. Arada kapsanmayan zaman bulunursa quality `GAP` olur; current window'da
açıkça görülen failure/retest olayları yine uygulanabilir.
