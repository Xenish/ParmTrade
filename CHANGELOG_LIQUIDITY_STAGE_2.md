# Liquidity Engine Stage 2 — Sweep / Reclaim / Taken

## Eklenenler

- Immutable `LiquidityEvent` ve `LiquidityEventType` domain sözleşmesi.
- `LiquidityCurrentContext` ile confirmed state / unconfirmed reference-price ayrımı.
- Candle-close sıralı, causal liquidity lifecycle replay.
- BUY_SIDE ve SELL_SIDE için simetrik SWEEP, RECLAIM ve TAKEN transition'ları.
- Repeated sweep/reclaim history ve sayaçları.
- Wick extension, ATR, close distance, candle range/body raw research metrikleri.
- Nearest liquidity, distance ve latest sweep/reclaim selector'ları.
- Stage 2 diagnostics ve bounded `recentEvents` projection yüzeyi.
- LS-01–LS-15 test paketi.

## Sözleşme sürümleri

- Market Structure Engine: `1.4.0 -> 1.5.0`
- Market Structure Schema: `1.8 -> 1.9`

## Semantic ayrım

- Boundary dışına wick + doğru tarafta close: `SWEEP` ardından ayrı `RECLAIM` event'i.
- Boundary ötesinde close: `TAKEN`; sweep/reclaim sayaçları artmaz.
- Reference price ile henüz kapanmamış timeframe cross'u pool status'unu değiştirmez.
- Engine LONG/SHORT veya trade kararı üretmez.

## Bilerek yapılmayanlar

- Sweep strength threshold'u ile valid/invalid classification yapılmadı.
- Sweep sayısından pool quality çıkarılmadı.
- Trade entry/exit veya reversal kararı eklenmedi.
- Stage 3 compact post-entry semantic projection'u eklenmedi.
