# ParmTrade — Aşama 16 Değişiklik Günlüğü

## Amaç

Aşama 15 onaylı sürümüne candle-by-candle TP/SL ve time-stop simülasyonu eklendi. Bu katman ölçüm amaçlıdır; legacy karar motorunu, WATCH/CONFIRMED kurallarını, sıralamayı veya lifecycle olaylarını değiştirmez.

## Yeni modül

- `tp_sl.py`
  - Saf ve direction-aware candle-by-candle motor
  - LONG/SHORT TP ve SL değerlendirmesi
  - `SIGNAL_CLOSE` ve `NEXT_CANDLE_OPEN` giriş modelleri
  - Aynı mumda TP+SL belirsizliği için `CONSERVATIVE`, `OPTIMISTIC`, `EXCLUDE`
  - `TIME_STOP`, `MAX_HOLD_REACHED` ve `DATA_UNAVAILABLE`
  - Yüzdesel ve ATR tabanlı fiyat seviyeleri

## Senaryo matrisi

- TP %1 / SL %0.5
- TP %2 / SL %1
- TP %3 / SL %1
- TP %3 / SL %1.5
- TP 1 ATR / SL 0.5 ATR
- TP 1.5 ATR / SL 1 ATR

Her kaynak; 6 senaryo × 2 giriş modeli × 3 ambiguity policy için ayrı ve deterministik simulation kaydı üretir.

## Ayrı ölçüm evrenleri

- `lifecycle_tp_sl_simulations.jsonl`: initial lifecycle girişleri
- `snapshot_tp_sl_simulations.jsonl`: snapshot bazlı girişler
- `tp_sl_simulation_summary.json`: iki evrenin ayrı özeti

Lifecycle ve snapshot simülasyonları aynı tabloda birleştirilmez.

## Veri ve look-ahead güvenliği

- ATR senaryoları yalnız kaynak snapshot/lifecycle başlangıcında dondurulan `atr14_1h` değerini kullanır.
- Gelecekte hesaplanan ATR kullanılmaz.
- `NEXT_CANDLE_OPEN`, exact sonraki 15 dakikalık mumu zorunlu tutar.
- Mum boşluğu veya eksik exact giriş mumu `DATA_UNAVAILABLE` üretir.
- Aynı değerlendirme çağrısında lifecycle, snapshot ve normal outcome verileri run-local bellek paylaşımıyla tek mum isteğini kullanabilir; persistent cache eklenmemiştir.

## Result basis

Bütün sonuçlar:

- `resultBasis = GROSS_PRICE_MOVEMENT`
- `feesIncluded = false`
- `slippageIncluded = false`
- `fundingCostIncluded = false`

olarak etiketlenir.

## Resume ve artifact güvenliği

- Simulation ID; universe, source, entry model, scenario config hash ve ambiguity policy üzerinden deterministiktir.
- Resume/rebuild duplicate simulation üretmez.
- Değerlendirilmiş kayıtlar yeniden PENDING hâle gelmez.
- Scenario config, model metadata ve TP/SL sürüm uyuşmazlıkları checkpoint öncesinde reddedilir.
- Pre-Stage-16 run resume edildiğinde TP/SL artifact'i sessizce backfill edilmez.

## Korunan davranışlar

- Legacy score ve `scoreBreakdown`
- WATCH/CONFIRMED
- Setup type ve sıralama
- Legacy lifecycle olayları
- Lifecycle/snapshot outcome
- Stage 9 request benchmark
- Stage 10 metadata/config hash altyapısı
- Stage 11 breakout tracking
- Stage 12 shadow skorlar
- Stage 13 opportunity type
- Stage 14 market phase
- Stage 15 snapshot contract ve run-local version politikası
