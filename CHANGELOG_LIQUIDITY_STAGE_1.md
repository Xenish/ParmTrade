# Liquidity Engine Stage 1 — Pool Detection

## Eklenenler

- `market_structure/liquidity.py` bağımsız liquidity pool detector.
- `LiquiditySide`, `LiquidityPoolStatus` ve `LiquidityPool` domain modelleri.
- Confirmed `PivotKind.HIGH -> BUY_SIDE`, `PivotKind.LOW -> SELL_SIDE` mapping'i.
- Mevcut, outcome-tuned olmayan ATR proximity radius'u ile deterministic clustering.
- S/R padding'inden bağımsız median/MAD pool geometrisi.
- 15m ve 1h timeframe output'larına additive `liquidity` namespace'i.
- Pool count diagnostics ve projection'da canonical pool + ID selector desteği.
- LP-01–LP-10, KOMAUSDT ve S/R ayrımı regresyon testleri.

## Sözleşme sürümleri

- Market Structure Engine: `1.3.5 -> 1.4.0`
- Market Structure Schema: `1.7 -> 1.8`

## Bilerek yapılmayanlar

- Sweep, reclaim veya taken transition'ı üretilmedi.
- Candle outcome'una göre threshold tuning yapılmadı.
- S/R zone builder, directional state veya structural importance değiştirilmedi.
- Pool sayısı/teması üzerinden quality ya da trade kararı üretilmedi.

## Compatibility

- Native snapshot'ta pool selector'ları entity objeleri taşır.
- Bounded persistence projection'da `buySidePools` ve `sellSidePools`, canonical
  `pools` listesindeki `liquidityPoolId` referanslarına çevrilir.
- Stage-0 semantic fixture yalnız yeni engine/schema metadata sürümleri ve bunların
  türettiği config/semantic hash için bilinçli olarak yenilendi.
