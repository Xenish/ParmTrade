# Aşama 16 — Candle-by-Candle TP/SL Uygulama Notları

## Motor sözleşmesi

`simulate_tp_sl()` mutlak TP ve SL fiyat seviyelerini alır; mumları open time sırasına göre işler. Her mumda önce TP/SL dokunmaları, ardından candle-close time stop ve max-hold kontrolleri değerlendirilir.

## Giriş modelleri

### SIGNAL_CLOSE

- Kaynak sinyal/snapshot kapanış fiyatını kullanır.
- `entryModelIdealized = true` olarak işaretlenir.
- Fiyat yolu, sinyal kapandıktan sonraki ilk 15 dakikalık mumla başlar.

### NEXT_CANDLE_OPEN

- Sinyal zamanına tam eşleşen sonraki mumun açılışını kullanır.
- Exact mum bulunmazsa `DATA_UNAVAILABLE` üretir.

## Ambiguous mum

Aynı mumun high/low değerleri TP ve SL seviyelerinin ikisine de değerse gerçek sıra OHLC verisinden bilinemez:

- Raw: `AMBIGUOUS_BOTH_HIT`
- Conservative: `STOP_LOSS`
- Optimistic: `TAKE_PROFIT`
- Exclude: resolved return yok, `excludedFromStatistics = true`

Raw belirsizlik bilgisi hiçbir policy'de silinmez.

## Time stop ve max hold

- Standart senaryolar 240 dakikalık candle-close time stop kullanır.
- Motor, time stop tanımlanmayan senaryolar için ayrıca `MAX_HOLD_REACHED` destekler.
- TP veya SL aynı mum içinde time stop'tan önce kontrol edilir.

## ATR senaryosu

ATR seviyesi kaynak kayıt oluşturulurken dondurulur:

- Lifecycle: initial snapshot ATR14 1h
- Snapshot: ilgili snapshot'ın `features.atr14_1h` değeri

Evaluation sırasında gelecekteki mumlardan ATR yeniden hesaplanmaz.

## Artifact modeli

Her simulation kaydı şunları taşır:

- Universe ve source kimliği
- Entry modeli ve fiyatı
- Scenario ve scenario config hash
- Ambiguity policy
- TP/SL absolute fiyatları
- Raw/resolved exit türleri
- Holding süresi ve gross directional return
- Veri yetersizliği nedeni
- Sürüm ve model metadata referansı

## Kapsam dışı

- Komisyon
- Spread
- Slippage
- Funding cost
- Position sizing
- Gerçek emir fill modeli
- 1 dakikalık ambiguous çözümleyici
