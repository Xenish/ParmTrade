# ParmTrade Liquidity Engine — Stage 3 Uygulama Raporu

## Sonuç

Stage 3, Stage 2'nin native liquidity lifecycle'ını bounded post-entry persistence ve
Analysis Lab tüketim katmanına bağladı. Kalıcı kayıt `semantic.liquidity` altında yalnız
nearest pool, latest lifecycle event, sayaç ve bars-since alanlarını taşır.

Native pool/event listeleri ile full event history kalıcı artefakta yazılmaz.

## Compact sözleşme

Her 15m/1h semantic özetinde:

- nearest buy/sell liquidity pool,
- buy/sell ATR distance,
- active buy/sell pool count,
- latest buy/sell sweep, sweep-reclaim ve taken event,
- bars since buy/sell sweep,
- current-bar sweep/reclaim/taken boolean'ları,
- cumulative buy/sell sweep ve reclaim count

saklanır. Nearest pool dokuz, event yedi alanla sınırlandırılmıştır.

## S/R'dan bağımsızlık

Liquidity compact nesneleri `liquidityPoolId`, `poolId` ve `eventId` ile çözülür.
S/R `zoneId`, directional state, role veya zone selector'ları liquidity projection'ına
girdi değildir. İki family yalnız causal pivot kaynağını ortak kullanır.

## Sürüm ve provenance

- Native engine/schema: `1.5.0 / 1.9` (Stage 2 lifecycle sözleşmesi; yeniden bump edilmedi).
- Integration projection: `2.1-shadow` (native bounded projection şekli değişmedi).
- Durable compact projection: `POST_ENTRY_RESEARCH_COMPACT_V2`.
- Durable summary: `3.0-semantic-liquidity`.
- Yeni ref biçimi: `engine:schema:projection:historyScope:config:symbol:time`.

Eski Compact V1 ile semantic 2.0/2.1 kayıtları okunabilir ve eski ref biçimiyle
doğrulanabilir.

## Delta ve transition

Numeric delta extraction 15m/1h liquidity distance, sweep count ve reclaim count
alanlarını kapsar. Transition katmanı şu causal event adlarını üretir:

```text
LIQUIDITY_POOL_APPROACHED
BUY_SIDE_SWEEP
BUY_SIDE_RECLAIM
SELL_SIDE_SWEEP
SELL_SIDE_RECLAIM
BUY_SIDE_TAKEN
SELL_SIDE_TAKEN
```

Pool approached olayı, distance'ın azalırken 1 ATR eşiğine girmesidir. Bu yalnız
research transition tanımıdır; trading signal değildir.

## History ve leakage guard

Backtest snapshot'ları `FIXED_WARMUP_FULL_HISTORY` provenance'i taşır. Batch history
üst sınırı son scan point + T+240 olarak kalır. Yeni liquidity semantic full-history
kayıtları yalnız `historyCoverageThroughMs == analysisTimeMs` ise doğrulanır; stale
history kalıcı research evidence olarak kabul edilmez.

Entry snapshot aynı compact liquidity semantiğini saklar. Event time alanları mevcut
analysis time sonrasına geçemez.

## KOMAUSDT boyut doğrulaması

| Artifact | Byte |
|---|---:|
| Full native Market Structure snapshot | 4,633,958 |
| Durable compact raw record | 24,958 |

Compact kayıt native payload'dan yaklaşık 185.7 kat küçüktür ve 50 KB kabul sınırının
altındadır.

## Regression sınırı

- S/R ve imbalance/FVG üretim algoritmaları değiştirilmedi.
- Native liquidity lifecycle matematiği değiştirilmedi.
- Eski post-entry artifact schema'ları okunabilir kaldı.
- Production candidate/scanner decision path'i değiştirilmedi.

## Değişen dosyalar (audit envanteri)

- `main.py`
- `post_entry_research/market_structure_snapshot.py`
- `post_entry_research/collector.py`
- `post_entry_research/deltas.py`
- `post_entry_research/transitions.py`
- `post_entry_research/analysis_lab/registry.py`
- `test_market_structure_liquidity_stage3.py`
- `test_market_structure_v134_backtest_semantics.py`
- `test_post_entry_stage4_hardening.py`
- `CHANGELOG_LIQUIDITY_STAGE_3.md`
- `IMPLEMENTATION_REPORT_LIQUIDITY_STAGE_3.md`
- `TEST_REPORT_LIQUIDITY_STAGE_3.txt`
- `SHA256SUMS.txt`
