# Market Structure V1.3.5 — Research Evidence + Structure Interaction

## Amaç

Bu sürüm V1.3.4 core S/R/FVG karar semantiğini yeniden optimize etmez. İki yeni causal araştırma yüzeyi ekler:

1. FVG origin cleanliness / pre-traded evidence.
2. Entry anında görülen aynı resistance zone'un post-entry interaction trajectory'si.

## 1. FVG Origin Cleanliness

Her raw imbalance candidate creation anında şu evidence üretilir:

- `originCleanliness`: `CLEAN | PRETRADED | UNKNOWN`
- `originCleanlinessBasis`: `LAST_CONFIRMED_DIRECTIONAL_PIVOT_BEFORE_FORMATION`
- `originAnchorPivotId`
- `originAnchorPivotTimeMs`
- `originPriorOverlapCount`
- `originPriorWickOverlapCount`
- `originPriorBodyOverlapCount`
- `originPriorOverlapPct`

Scope keyfi N-bar lookback değildir. Bullish gap için formation candle A'dan önceki son confirmed swing-low; bearish gap için son confirmed swing-high anchor alınır. Yalnız A candle'ından önceki causal leg incelenir.

**Önemli:** Bu evidence `classify_raw_imbalance()` sonucunu değiştirmez. `originCleanlinessDecisionImpact = NONE_RESEARCH_ONLY` olarak tutulur. Önce yeni backtestlerde davranışını ölçmek gerekir.

## 2. Structure Interaction

Stage-5 derived path'e `structureInteraction` eklendi.

Entry anında 15m ve 1h için upside resistance barrier şu öncelikle seçilir:

1. `INSIDE_RESISTANCE`
2. `CROSSED_UNCONFIRMED_RESISTANCE`
3. `NEAREST_RESISTANCE`
4. `NO_RESISTANCE`

Seçilen `zoneId` ve entry geometry dondurulur. Sonraki snapshotlarda nearest zone değişse bile anchor değiştirilmez.

Araştırma state'leri:

- `UNAVAILABLE`
- `NO_BARRIER`
- `BELOW_BARRIER`
- `TESTING`
- `CROSSED_UNCONFIRMED`
- `ACCEPTED_ABOVE`
- `REJECTED_BELOW`
- `FAILED_BREAK`

Observation basis: current closed 15m snapshot close. Bu sürüm bilinçli olarak wick-temelli rejection tahmini yapmaz.

Persist edilen evidence:

- entry zone ID / bounds / validated bounds
- entry importance / relevance / directional state
- entry distance pct / ATR
- current zone role / relevance / crossed status
- `everTested`, `everAcceptedAbove`, `everRejectedBelow`, `everFailedBreak`
- first-event timestamps
- last state-change timestamp

## 3. Compact persistence / semantic summary

Compact semantic summary wire version:

- `2.0-semantic` -> legacy readable
- `2.1-semantic` -> current

Projection version:

- `2.1-shadow`

Yeni summary crossed-unconfirmed zone identity listelerini ve nearest FVG origin-cleanliness evidence'ını persist eder.

Eski 2.0 artifacts okunabilir. Ancak 2.0 yalnız crossed-unconfirmed **count** sakladığı için exact crossed barrier ID'si reconstruct edilemiyorsa yeni StructureInteraction o timeframe'i açıkça `UNAVAILABLE / CROSSED_RESISTANCE_IDENTITIES_UNAVAILABLE` yapar; `NO_RESISTANCE` uydurmaz.

## 4. Versionlar

- MarketStructure engine: `1.3.5`
- MarketStructure schema: `1.7`
- Compact projection: `2.1-shadow`
- Semantic summary: `2.1-semantic`
- Stage-5 derived schema: `1.2`
- Stage-5 derived engine: `1.2-shadow`
- StructureInteraction: `1.0-research`

## 5. Analysis Lab feature'ları

FVG cleanliness:

- `nearestBullishFvgOriginCleanliness15m`
- `nearestBearishFvgOriginCleanliness15m`
- `nearestBullishFvgPriorOverlapPct15m`
- `nearestBearishFvgPriorOverlapPct15m`
- aynı dört feature'ın `1h` versiyonu

Structure interaction:

- `upsideBarrierState15m / 1h`
- `upsideBarrierEntryContext15m / 1h`
- `upsideBarrierAcceptedAbove15m / 1h`
- `upsideBarrierFailedBreak15m / 1h`
- `upsideBarrierRejectedBelow15m / 1h`

## 6. Bilinçli olarak yapılmayanlar

- S/R pivot threshold tuning yok.
- Structural importance/relevance değişmedi.
- FVG classifier threshold değişmedi.
- FVG cleanliness henüz blocker/bonus değil.
- StructureInteraction henüz Decision Engine input'u değil; research-only.
- Wick-aware interaction state yok; close-confirmation odaklı.

## 7. Performance

Engine zaten S/R için pivotları hesaplıyordu. V1.3.5 FVG cleanliness aynı pivot setini reuse eder. Legacy V1.2 FVG compatibility view da aynı raw candidate/observation setini reuse eder; gereksiz ikinci FVG/pivot taraması eklenmez.

## 8. Backward compatibility

- V1.1 Stage-5 derived artifacts okunabilir.
- V1.3.4 `2.0-semantic / 2.0-shadow` compact MarketStructure artifacts okunabilir.
- Gerçek 1 günlük eski run üzerinde 1,513 feature row + 1,281 raw MarketStructure record yeni validator ile başarıyla açıldı.
