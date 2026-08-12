# ParmTrade Liquidity Engine — Stage 2 Uygulama Raporu

## Sonuç

Stage 2, Stage 1 pool detector üzerine candle-close causal state machine ekler:

```text
ACTIVE
├── wick cross + correct-side close -> SWEEP -> RECLAIMED
└── close beyond boundary           -> TAKEN

RECLAIMED
└── yeni wick cross                 -> SWEEP -> RECLAIMED
```

`TAKEN` terminaldir. Taken bölge yakınında daha sonra confirmed olan yeni pivot, eski
taken entity'ye merge edilmez; yeni liquidity pool olarak başlar.

## Causal replay sırası

Her timeframe candle'ında:

1. Candle açılmadan önce available olan pool'lar mevcut geometrileriyle işlenir.
2. Touch/cross/close relation immutable event evidence olarak kaydedilir.
3. Ancak candle kapandıktan sonra o candle ile confirmed olan pivot create/merge edilir.

Bu sıra, daha sonra confirmed olan pivot fiyatının geçmiş sweep geometrisine sızmasını
engeller. Confirmation candle yeni pool'u touch/sweep edemez.

## Sweep / Taken ayrımı

BUY_SIDE için:

- `high > pool.high` ve `close <= pool.high`: `BUY_SIDE_SWEEP` +
  `BUY_SIDE_SWEEP_RECLAIM`.
- `close > pool.high`: `BUY_SIDE_LIQUIDITY_TAKEN`.

SELL_SIDE simetriktir. Accepted close, sweep sayacına yazılmaz; böylece boundary cross
kanıtı ile rejection semantiği birbirine karışmaz.

## Raw evidence

Her event immutable dataclass olarak şunları saklar:

- event/pool ID, event type ve semantic type,
- source candle open/close ve `availableAtMs`,
- event anındaki pool low/high geometrisi,
- price, close relation ve side,
- wick extension absolute/pct/ATR,
- close distance ATR,
- candle range ATR, body ATR ve body fraction.

SWEEP ve RECLAIM aynı candle'da oluşsa bile ayrı event'lerdir. Eski event update veya
delete edilmez.

## MTF unconfirmed context

Closed timeframe replay'i pool status'unun tek structural truth kaynağıdır. Daha güncel
15m/external reference price 1h pool boundary'sini aşarsa:

```text
ABOVE_POOL_UNCONFIRMED
BELOW_POOL_UNCONFIRMED
```

context'i gösterilir; `TAKEN` transition'ı ancak ilgili timeframe candle close'u replay'e
girdiğinde gerçekleşir.

## Native output

Liquidity namespace'e eklendi:

- `recentEvents`
- `nearestBuySideLiquidity`, `nearestSellSideLiquidity`
- nearest distance pct/ATR alanları
- latest buy/sell sweep selector'ları
- latest buy/sell sweep-reclaim selector'ları

Recent yüzey son 50 event'i ve selector çözümlemesi için gerekli en son event'leri taşır.
Bu yalnız payload/persistence sınırıdır; classification threshold'u değildir. Native pool
entity'leri immutable full event history'yi korur.

## Diagnostics

- active buy/sell pool count
- buy/sell sweep count
- buy/sell reclaim count
- taken pool count

Operational active tanımı `status != TAKEN` şeklindedir; RECLAIMED pool tekrar sweep
görebildiği için active sayılır.

## KOMAUSDT doğrulaması

| TF | Pool | Active buy/sell | Sweep buy/sell | Reclaim buy/sell | Taken |
|---|---:|---:|---:|---:|---:|
| 15m | 33 | 8 / 2 | 9 / 5 | 9 / 5 | 23 |
| 1h | 33 | 7 / 4 | 26 / 8 | 26 / 8 | 22 |

Projection `965,157` byte ile mevcut 1 MB acceptance sınırında kaldı.

## Regression sınırı

- S/R zone üretimi, directional state ve structural importance değişmedi.
- Imbalance/FVG output'u değişmedi.
- Liquidity engine herhangi LONG/SHORT veya trade decision üretmiyor.
- Stage-0 fixture yalnız engine/schema metadata sürümleri ve türetilmiş hash için
  bilinçli güncellendi.

## Değişen dosyalar (audit envanteri)

- `market_structure/models.py`
- `market_structure/liquidity.py`
- `market_structure/engine.py`
- `market_structure/__init__.py`
- `market_structure/version.py`
- `market_structure_projection.py`
- `fixtures/post_entry_stage0_baseline_v1_2.json`
- `test_market_structure_liquidity_stage2.py`
- `test_market_structure_integration.py`
- `CHANGELOG_LIQUIDITY_STAGE_2.md`
- `IMPLEMENTATION_REPORT_LIQUIDITY_STAGE_2.md`
- `TEST_REPORT_LIQUIDITY_STAGE_2.txt`
- `SHA256SUMS.txt`

## Stage 3'e bırakılanlar

- Post-entry durable `semantic.liquidity` compact summary.
- bars-since sweep/reclaim compact alanları.
- Analysis Lab feature path ve incremental-information değerlendirmesi.
