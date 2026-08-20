# POST-ENGINEERING FUTURE-FIELD GUARD COLLISION AUDIT

Baseline: `PHASE8_TARGET_AWARE_REMAINING_GEOMETRY_COMPAT_FIX_COMPLETE`.

The audit cross-checked recursive causal guards against real current Stage4/Stage5/target-aware/Q10/micro producer rows and source-schema field enumeration. Blanket future-prefix removal was not used.

## Guard families

| Guard | Deny families / tokens | Current exact causal exceptions |
|---|---|---|
| Phase8 structural provenance | `future*`, `final*`, `eventual*`, `remaining*`, `postTouch*`, `postEntryEventual*`, `TP_FIRST`, `SL_FIRST` | only the four target-aware `remainingLower/Upper/DistancePct/DistanceAtr` fields under TP2/TP3 bearish FVG/liquidity-void level paths |
| Stage4 collector feature guard | global future-label denylist | current MarketStructure semantic remaining geometry and exact target/downside target-aware FVG/void geometry paths |
| Stage5 derived guard | tokenized `future`, `remaining`, `final peak`, `shortMfe/shortMae/shortOpportunity`, long-exit/flip/final-peak label families | no blanket prefix exceptions; running/history causal forms remain legal by token semantics |
| Q10 causal guard | `future*`, `final*`, `eventual*`, `remaining*`, `postTouch*`, `preTouch*`, `trueBad*`, `falseBad*`, `shortMfe*`, `shortMae*`, `outcome*` | no new exception required by current Q10 producer schema |
| Stage7 PolicyObservation guard | `future*`, `remaining*`, `final*`, `postTouch*`, `preTouch*`, `peakLock*`, `eventual*` | hardening adds exact path-scoped current Stage4 target/downside-target geometry and MarketStructure nearest-FVG geometry only |

## Current target-aware source-schema enumeration

The real current target-aware TP2/TP3 fixture produced 224 traversed paths and 48 unique field names:

```text
bearishFvg
bearishLiquidityVoid
count15m
count1h
currentPriceContext
directionalState
distanceAtr
distancePct
firstOpposingLevel
high
imbalanceId
levelId
levels
lifecycleStatus
low
lower
originCleanliness
originPriorOverlapPct
payload
rawObstructionCount
reactionCount
relevanceStatus
remainingDistanceAtr
remainingDistancePct
remainingLower
remainingUpper
resistance
roleFlipCount
state
structural
structuralImportance
structuralRelevance
successfulReactionCount
targetAware
targetPct
targetPrice
timeframe
totalCount
touchCount
tp2
tp3
type
upper
validatedHigh
validatedLow
widthAtr
widthPct
zoneId
```

Phase8 `_forbidden_paths` result over this current real producer shape: **0 false-positive paths**.

## Concrete collisions discovered

### C1 — Stage7 PolicyObservation guard vs current causal `remaining*` geometry

**Baseline failure:** real current Stage4+Stage5 `PolicyObservation.from_source_rows(...)` rejected causal fields already validated by Stage4, including:

- target-aware bearish FVG/void `remainingLower`, `remainingUpper`, `remainingDistancePct`, `remainingDistanceAtr`;
- downside target-aware bullish FVG/void equivalents;
- current MarketStructure semantic nearest-FVG remaining geometry.

**Frozen authority:** Stage4 current causal producer and its path-scoped causal exceptions; target-aware/MarketStructure temporal validation remains authoritative.

**Minimum fix:** `post_entry_research/policy_simulator/models.py` gained exact full-match path allow rules. No policy decision or producer semantics changed.

**Negative controls retained:** `remainingFuturePath`, `remainingLongMfePct`, `remainingFuturePeak`, arbitrary `remaining*` nesting and non-allowed target paths still reject.

### C2 — Phase8 `remaining*` geometry

This was already corrected in the declared baseline package. Hardening re-ran it as a regression rather than changing it again. TP2/TP3 bearish FVG/liquidity-void exact geometry remains allowed and all other `remaining*` families remain forbidden.

## Other guards

- Real current Q10 causal producer rows: no collision.
- Real current micro 1m rows: no recursive collision.
- Real current Stage5 derived rows: no collision.
- Real current FULL_TRACE Stage4/MarketStructure output: all newly added MarketStructure summary paths are under the telemetry subtree and do not collide with causal guards.

## Temporal causality

No field-name exception changes temporal causality. Existing entity/source cutoff checks remain in force; future timestamps are still rejected independently of whether a field name is a permitted current geometry field.

## Final collision outcome

```text
legitimate current causal field accidentally rejected by guard = 0
```

for the exercised current producer schemas after the two baseline/hardening compatibility corrections.
