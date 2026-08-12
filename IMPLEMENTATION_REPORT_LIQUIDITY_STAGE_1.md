# ParmTrade Liquidity Engine — Stage 1 Uygulama Raporu

## Sonuç

Stage 1, mevcut confirmed pivot truth'undan bağımsız liquidity pool entity'leri
üretir. Sweep/reclaim state machine bu aşamada çalışmaz; bütün pool'lar `ACTIVE`
olarak initialize edilir.

## S/R kopyası olmamasını sağlayan sınır

Liquidity ve S/R yalnız causal input'u paylaşır:

```text
detect_pivots()
├── build_support_resistance_zones() -> role, reaction, break, importance
└── detect_liquidity_pools()         -> side, cluster topology, availability
```

Liquidity detector:

- `SupportResistanceZone` oluşturmaz veya reuse etmez.
- S/R zone padding'ini kullanmaz.
- Directional state, reaction, break veya structural importance üretmez.
- Kendi `liquidityPoolId`, `LiquiditySide` ve `LiquidityPoolStatus` sözleşmesini taşır.
- Yalnız confirmed swing fiyatlarının median merkezini ve median absolute deviation
  genişliğini temsil eder.

Clustering için yeni outcome-tuned parametre eklenmedi. Mevcut config'deki
`merge_distance_atr` yalnız topolojik yakınlık radius'u olarak kullanılır. Later bridge
pivot iki tarihsel pool'u coalesce etmez; en yakın tek pool'a deterministic atanır.

## Causality

- Detector candle veya future data tüketmez; sadece `detect_pivots()` çıktısı alır.
- `firstAvailableAtMs`, ilk source pivot'un `confirmedAtMs` değeridir ve immutable kalır.
- Yeni confirmed pivot merge olduğunda yalnız `lastUpdatedAtMs` ve robust cluster
  geometrisi güncellenir.
- Aynı cutoff ile future candle eklenmiş input ve prefix input birebir aynı liquidity
  snapshot'ını üretir.

## Output

Her timeframe'e additive namespace eklendi:

```text
liquidity
├── pools
├── buySidePools
└── sellSidePools
```

Diagnostics:

```text
liquidityPoolCount
buySideLiquidityPoolCount
sellSideLiquidityPoolCount
```

Persistence projection canonical `pools` entity listesini bir kez saklar; side selector
listeleri ID referanslarına dönüştürülür.

## KOMAUSDT manuel fixture

`2026-07-27..2026-08-10` validation verisinin mevcut rolling window'unda:

| Timeframe | Pool | Buy-side | Sell-side | Clustered | Clustered buy/sell |
|---|---:|---:|---:|---:|---:|
| 15m | 22 | 12 | 10 | 17 | 9 / 8 |
| 1h | 26 | 15 | 11 | 11 | 4 / 7 |

Native snapshot `7,204,620` byte, canonical projection `883,935` byte ölçüldü ve mevcut
1 MB projection acceptance sınırında kaldı.

## Sürüm ve baseline gate

- Engine `1.4.0`, schema `1.8` oldu.
- Frozen Stage-0 fixture'da scanner/lifecycle/decision alanı değişmedi.
- Yalnız market-structure engine/schema sürümleri ve bunların türettiği metadata
  hash'leri bilinçli olarak yenilendi.

## Değişen kod ve test alanları

- `market_structure/models.py`
- `market_structure/liquidity.py`
- `market_structure/engine.py`
- `market_structure/__init__.py`
- `market_structure/version.py`
- `market_structure_projection.py`
- `test_market_structure_liquidity_stage1.py`
- `test_market_structure_v134_integration.py`
- `test_market_structure_integration.py`
- Stage-0 fixture/hash assertions
- Release SHA whitelist

## Stage 2'ye bırakılanlar

- TOUCH/SWEEP/RECLAIM/TAKEN event modeli ve raw evidence.
- Candle relation ve same-candle/next-candle reclaim semantiği.
- MTF crossed-unconfirmed context.
- Repeated sweep counters ve raw strength features.
