# Aşama 16 — Candle-by-Candle TP/SL Motoru

## Amaç

Sinyalden sonraki mumları sırayla işleyerek farklı TP/SL ve time-stop senaryolarını simüle etmek.

Bu sonuçlar gerçek net P&L değildir.

## Kapsam dışı

- Komisyon
- Spread
- Slippage
- Funding cost
- Portföy ve position sizing
- Gerçek emir simülasyonu
- Karar motoru değişikliği

## 1. Pure engine

```python
def simulate_tp_sl(
    candles,
    direction,
    entry_price,
    take_profit,
    stop_loss,
    max_holding_minutes,
    ambiguous_policy,
):
    ...
```

Girdi mumları kronolojik olmalı.

## 2. Entry modelleri

En az iki model:

```text
SIGNAL_CLOSE
NEXT_CANDLE_OPEN
```

Çıktıda açıkça sakla:

```json
{
  "entryModel": "NEXT_CANDLE_OPEN",
  "entryPrice": 0.1605
}
```

`SIGNAL_CLOSE`, teorik/idealized model olarak etiketlenmeli.

## 3. Senaryo matrisi

İlk kapsam:

```text
TP %1 / SL %0.5
TP %2 / SL %1
TP %3 / SL %1
TP %3 / SL %1.5

TP 1 ATR / SL 0.5 ATR
TP 1.5 ATR / SL 1 ATR
```

Config'ten üretilebilir; hard-coded tekrarlar olmasın.

ATR senaryosunda snapshot zamanındaki ATR kullanılmalı. Gelecek ATR kullanılmamalı.

## 4. Exit türleri

```text
TAKE_PROFIT
STOP_LOSS
TIME_STOP
MAX_HOLD_REACHED
AMBIGUOUS_BOTH_HIT
DATA_UNAVAILABLE
```

## 5. Aynı mumda TP ve SL

OHLC ile sıra bilinmez.

Raw sonuç:

```text
AMBIGUOUS_BOTH_HIT
```

Her zaman korunmalı.

Çözüm politikaları:

```text
CONSERVATIVE → SL_FIRST
OPTIMISTIC   → TP_FIRST
EXCLUDE      → istatistikten çıkar
```

Varsayılan:

```text
CONSERVATIVE
```

Resolved sonuç raw ambiguity'yi silmemeli.

## 6. Opsiyonel 1m çözümleme

Yalnız ambiguous 15m mumlar için 1m veri çekme extension point bırakılabilir.

Bu aşamada uygulanırsa:

- Yalnız ambiguous sembol/zaman aralığı çekilmeli.
- 1m veri yoksa policy'ye dönülmeli.
- Bütün run için 1m veri çekilmemeli.

## 7. Result basis

Her sonuç:

```json
{
  "resultBasis": "GROSS_PRICE_MOVEMENT",
  "feesIncluded": false,
  "slippageIncluded": false,
  "fundingCostIncluded": false
}
```

taşımalı.

## 8. Snapshot ve lifecycle simülasyonu

Ayrı evrenler:

```text
Initial lifecycle entry simulations
Snapshot entry simulations
```

Aynı tabloda karıştırılmamalı.

## 9. Testler

En az:

1. LONG TP.
2. LONG SL.
3. SHORT TP.
4. SHORT SL.
5. Time stop.
6. Max hold.
7. Aynı mum both hit raw ambiguous.
8. Conservative SL seçer.
9. Optimistic TP seçer.
10. Exclude resolved return üretmez.
11. SIGNAL_CLOSE entry doğru.
12. NEXT_CANDLE_OPEN entry doğru.
13. ATR, snapshot ATR kullanır.
14. Future ATR kullanılmaz.
15. Gross etiketleri bulunur.
16. Resume duplicate simulation üretmez.
17. Lifecycle/snapshot simulation ayrıdır.
18. Tüm testler geçer.

## Kabul kriteri

Motor deterministik, direction-aware, candle-by-candle ve ambiguity-aware olmalıdır.
