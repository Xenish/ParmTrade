# Aşama 11 — Breakout Attempt Tracking

## Eklenenler

- Deterministik `detect_breakout_attempts(closed_15m)` analiz fonksiyonu.
- Attempt statüleri: `HOLDING` ve `FAILED`.
- Attempt kimliği: breakout mumunun açılış zamanı + normalize edilmiş seviye.
- Attempt başına breakout seviyesi, mum zamanları, failure zamanı, bars-since ve retest bilgisi.
- Legacy `calculate_breakout()` çıktısının attempt modelinden türetilmesi.
- Snapshot alanları:
  - `breakoutAttempts`
  - `initialVisibleBreakoutAttempt`
  - `latestBreakoutAttempt`
  - `initialBreakoutLevel`
  - `latestBreakoutLevel`
  - `initialSetupHolding`
  - `latestBreakoutAttemptHolding`
  - `breakoutAttemptCount`
  - `retestCount`
- LIVE ve batch lifecycle alanları:
  - immutable `initialBreakoutAttempt`
  - güncellenebilir `latestBreakoutAttempt`
  - dedupe edilen `breakoutAttemptHistory`
- PARTIAL veri için breakout lifecycle state koruması.
- Legacy history kayıtları için additive migration varsayılanları.
- Feature ownership sözleşmesine breakout tracking feature’ları.

## Değişmeyenler

- Legacy skor hesaplaması.
- WATCH / CONFIRMED kararı.
- Legacy result sıralaması.
- Lifecycle event kuralları.
- Outcome hesaplamaları.
- Batch point sırası, resume, checkpoint ve paralelleştirme davranışı.

## Failure semantiği

Yeni model, ilk breakout seviyesi hâlâ korunurken daha yüksek seviyedeki son lokal breakout denemesinin başarısız olmasını ayrı gösterebilir. Legacy `breakoutFreshness`, `setupType`, skor ve karar çıktıları değiştirilmemiştir.

## Observation-window düzeltmesi

- Matched result içine API çağrısı oluşturmayan compact `breakoutObservationWindow` eklendi.
- Lifecycle'a `lastBreakoutObservationCloseTime`, `breakoutTrackingQuality` ve
  `breakoutObservationGapDetected` alanları eklendi.
- Detector'ın 8 mumluk origin penceresinden çıkan HOLDING attempt'ler, cursor sonrasındaki
  observation mumlarıyla güncelleniyor.
- Geniş step içinde failure ardından recovery gerçekleşse bile ilk failure zamanı korunuyor.
- Retest candle close time'ları set mantığıyla dedupe ediliyor.
- PARTIAL snapshot observation cursor'ını veya breakout history'yi değiştirmiyor.
- Kapsanmayan aralıklar `GAP`, eski cursorsuz kayıtlar `UNKNOWN_LEGACY` olarak işaretleniyor.
- Batch timeline/rebuild/resume observation-window sonucunu deterministik biçimde koruyor.

## Observation-window savunma düzeltmeleri

- İlk gözlem PARTIAL ise lifecycle artık yanlış biçimde `COMPLETE` kalite ilan etmiyor;
  cursor ilerlemeden `GAP` tracking quality ile başlıyor.
- `breakoutTrackingQuality` alanı bulunsa bile observation cursor'ı olmayan eski kayıtlar
  `UNKNOWN_LEGACY` olarak migrate ediliyor.
- Boş observation window, mevcut attempt history varsa yanlış `COMPLETE` güven üretmiyor.
- Legacy `UNKNOWN_LEGACY` kalite, sonraki gap tespitinde sessizce kesin `GAP` geçmişine
  dönüştürülmüyor; gap bayrağı ayrıca korunuyor.
