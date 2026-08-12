# KOMAUSDT Liquidity Stage 4 — Manuel Replay Kataloğu

Dataset: `KOMAUSDT_2026-07-27_2026-08-10`  
Analysis cutoff: `2026-08-10T00:00:00Z`  
Golden catalog hash: `c7e9c1c0dab7034542ecd41d5d9155fea2063a349af9a1d191b5bacced2bf5d5`

Bu katalog engine'in OHLC/event semantiğini sabitler ve TradingView üzerinde manuel
görsel kontrol için koordinat verir. Harici chart sign-off yapılmış sayılmaz.

| Vaka | Event zamanı (UTC) | TF | Pool range | Event | Source candle (ms) | Close relation |
|---|---|---|---:|---|---|---|
| Buy-side sweep + reclaim | 2026-07-27 04:30 | 15m | 0.007816–0.007816 | BUY_SIDE_SWEEP_RECLAIM | 1785125700000–1785126600000 | BELOW_POOL |
| Sell-side sweep + reclaim | 2026-07-27 08:15 | 15m | 0.007837–0.007837 | SELL_SIDE_SWEEP_RECLAIM | 1785139200000–1785140100000 | ABOVE_POOL |
| Liquidity taken | 2026-07-27 04:15 | 15m | 0.007759–0.007759 | SELL_SIDE_LIQUIDITY_TAKEN | 1785124800000–1785125700000 | BELOW_POOL |
| False intrahour sweep | 2026-08-05 12:00 | 1h | 0.012699–0.012699 | BUY_SIDE_SWEEP_RECLAIM | 1785927600000–1785931200000 | BELOW_POOL |
| Confirmed 1h acceptance | 2026-07-27 23:00 | 1h | 0.007569–0.007569 | SELL_SIDE_LIQUIDITY_TAKEN | 1785189600000–1785193200000 | BELOW_POOL |
| Repeated sweep | 2026-07-27 08:15 | 15m | 0.007837–0.007837 | SELL_SIDE_SWEEP_RECLAIM | 1785139200000–1785140100000 | ABOVE_POOL; count=4 |
| Pool + S/R overlap | 2026-07-27 04:15 | 15m | 0.007759–0.007759 | SELL_SIDE_LIQUIDITY_TAKEN | 1785124800000–1785125700000 | BELOW_POOL |
| Pool without S/R overlap | 2026-07-27 10:30 | 15m | 0.007928–0.007928 | BUY_SIDE_LIQUIDITY_TAKEN | 1785147300000–1785148200000 | ABOVE_POOL |

## SR01-benzeri kritik vaka

1h buy-side pool `0.012699` seviyesindedir. `2026-08-05 11:15–11:30 UTC`
15m candle'ı `0.012783` kapanış ve `0.012824` high ile pool üstünde geçici acceptance
gösterir. `11:45–12:00 UTC` candle'ı `0.012470` kapanış ve `0.012227` low ile yeniden
pool altına döner. 1h source candle `12:00 UTC` kapanışında pool altında olduğu için
native sonuç `BUY_SIDE_SWEEP_RECLAIM` + `BELOW_POOL` olur.

Event anındaki 1h S/R snapshot'ı ayrıca `1h:R:1785916800000` resistance zone'unun
`0.012648414285714286–0.012749585714285715` aralığıyla buy-side pool'u kapsadığını
kanıtlar. Böylece SR01 kabulü yalnız fiyat dizisine değil gerçek resistance context'ine
de bağlıdır.

## S/R bağımsızlık kanıtı

- Overlap vakasında pool `15m:LP:SSL:1785122100000`, S/R zone
  `15m:S:1785122100000` ile fiyat aralığında kesişir.
- Non-overlap vakasında pool `15m:LP:BSL:1785141000000` için kesişen S/R zone yoktur.
- Her iki eşleşme kararı event'in `availableAtMs` anındaki causal S/R snapshot'ında
  yapılır; final cutoff snapshot'ı geçmiş event'lere geri uygulanmaz.
- Eşleşme yalnız audit sırasında geometrik range karşılaştırmasıdır; liquidity kimliği,
  state'i veya lifecycle'ı S/R zone'dan türetilmez.
