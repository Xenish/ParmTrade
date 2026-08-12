# Aşama 11A — Breakout Observation Window Lifecycle Düzeltmesi

## Problem

`detect_breakout_attempts()` yalnız son sekiz mum içinde başlayan breakout denemelerini
üretir. Bir attempt bu origin penceresinden çıktıktan sonra lifecycle yalnız güncel kapanışı
kontrol ederse, arada gerçekleşen failure/recovery veya retest olayları kaybolabilir.

## Çözüm

- Her matched snapshot, mevcut 30 adet 15m mumdan üretilen compact
  `breakoutObservationWindow` taşır.
- Lifecycle, `lastBreakoutObservationCloseTime` cursor'ından sonraki mumları kronolojik işler.
- HOLDING attempt için:
  - `close <= level` ilk failure'ı sabitler.
  - `low <= level < close` başarılı retest olarak dedupe edilir.
  - Failure sonrasındaki mumlar retest sayılmaz.
- Observation işlemi, yeni detector attempt'leri merge edilmeden önce çalışır.
- `PARTIAL` snapshot cursor/history değiştirmez.
- Kapsanmayan zaman aralığı `GAP`, cursorsuz eski kayıt `UNKNOWN_LEGACY` olarak işaretlenir.
- Gap içinde açıkça görülen failure/retest uygulanabilir; ancak kalite tekrar `COMPLETE` yapılmaz.

## Yeni alanlar

Snapshot:

```text
breakoutObservationWindow
```

Lifecycle:

```text
lastBreakoutObservationCloseTime
breakoutTrackingQuality
breakoutObservationGapDetected
```

Quality değerleri:

```text
COMPLETE
GAP
UNKNOWN_LEGACY
```

## Uyumluluk

Bu düzeltme yalnız additive breakout lifecycle tracking alanlarını etkiler. Legacy:

- `calculate_breakout()` tuple sonucu
- skor
- WATCH / CONFIRMED
- setup type
- sıralama
- lifecycle event kuralları
- outcome

korunur.
