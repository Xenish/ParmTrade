# Implementation Report — Post-Entry Stage 4 v1.4 / Stage 4D Frozen Fixture Validation & Semantic Parity Fix

## Result

Stage 4 Full Feature Path architecture remains unchanged and has been hardened at the durable artifact boundary before Stage 5.

Legacy LONG scanner behavior, scanner request ordering, scoring, WATCH/CONFIRMED, opportunityType, lifecycle behavior, candidate variants, TP/SL, MFE/MAE and MarketStructure V1.1 mathematics are unchanged.

The hardening closes seven review findings:

1. persisted `features` are revalidated through the Stage-2 `FeatureSnapshotCore` contract;
2. persisted snapshot identity is re-derived from the Stage-1 domain contract;
3. persisted `latestClosed15mBar` now enforces OHLCV market invariants;
4. persisted raw MarketStructure event timestamps cannot exceed `analysisTimeMs`;
5. stateless point-fetch no longer emits fake `IGNITION` market phase candidates;
6. T0 timeline reuse eligibility uses the fact that the source row was a real legacy MATCHED result;
7. top-level `missingFeatures` is the union of core and artifact-level missing-data provenance.

## Changed files

Runtime / validation:

- `post_entry_research/collector.py`
- `main.py`

Regression / frozen example:

- `test_post_entry_stage4_hardening.py`
- `fixtures/post_entry_stage4_example_v1/fixture_metadata.json`
- `fixtures/post_entry_stage4_example_v1/post_entry_feature_path.jsonl`
- `fixtures/post_entry_stage4_example_v1/post_entry_collection_summary.json`

Documentation / delivery:

- `docs/POST_ENTRY_04_Full_Feature_Path_Collector.md`
- `CHANGELOG_POST_ENTRY_STAGE_4.md`
- `IMPLEMENTATION_REPORT_POST_ENTRY_STAGE_4.md`
- `TEST_REPORT_POST_ENTRY_STAGE_4.txt`
- `SHA256SUMS.txt`

No Stage-1/2/3 domain/core fixture is rewritten.

## 1. Persisted FeatureSnapshotCore revalidation

`validate_post_entry_feature_record()` now requires every Stage-2 core field to be present inside the persisted `features` mapping and reconstructs:

```text
core = {field: features[field] for field in FEATURE_SNAPSHOT_FIELDS}
```

The reconstructed core is passed again through:

```text
validate_feature_snapshot_core(core)
```

Therefore corruption introduced after collection is rejected when the JSONL store is reopened.

Verified mutations now rejected:

- `features.analysisPrice = -1`
- `features.signalCandleCloseTime > analysisTimeMs`
- `features.openInterestLatestTimestamp > analysisTimeMs`
- `features.priceChange1hPct = "oops"`

The JSONL loader converts such validation failures to `PostEntryArtifactCorruptionError` rather than silently loading the row.

## 2. Stage-1 identity revalidation

At the feature artifact boundary the row's lifecycle identity is re-derived with the approved Stage-1 builders:

```text
build_lifecycle_plan(...)
build_snapshot_identity(...)
```

The persisted values must exactly match the derived identity:

- `pathSnapshotId`
- `lifecycleId`
- `symbol`
- `sourceDirection`
- `entryTimeMs`
- `entryPrice`
- `analysisTimeMs`
- `minutesSinceEntry`
- `barsSinceEntry`
- `isEntrySnapshot`

Examples now rejected:

- T+45 with `minutesSinceEntry = 999`
- T+45 with `barsSinceEntry = 999`
- incorrect `isEntrySnapshot`
- mutated `entryTimeMs`
- negative `entryPrice`
- `sourceDirection = SIDEWAYS`

A valid T+45 row is explicitly regression-tested as `minutes=45`, `bars=3`, `isEntrySnapshot=false`.

## 3. latestClosed15mBar market invariants

Non-null OHLCV fields are now finite and semantically validated.

OHLC:

```text
open/high/low/close > 0
high >= low
high >= open
high >= close
low <= open
low <= close
```

Volume:

```text
volume >= 0
quoteVolume >= 0
```

Existing temporal invariant remains:

```text
openTimeMs <= closeTimeMs < analysisTimeMs
```

This is required before Stage 5 because running MFE/MAE will use the durable bar `high` and `low` values.

## 4. Raw MarketStructure temporal revalidation

The raw MarketStructure artifact remains a copy of frozen MarketStructure V1.1 output; engine mathematics are unchanged.

On artifact load/write, nested persisted event timestamps are recursively checked against the envelope `analysisTimeMs`.

Protected timestamp families:

```text
confirmed_at_ms
firstConfirmedAtMs
lastUpdatedAtMs
lastTouchTimeMs
lastBreakTimeMs
lastReclaimTimeMs
availableAtMs
firstMitigationTimeMs
fullyMitigatedAtMs
invalidatedAtMs
```

Every non-null value must be a non-negative integer and:

```text
timestamp <= analysisTimeMs
```

Future pivot confirmation, future zone confirmation/update/touch/break/reclaim and future FVG availability/mitigation/invalidation are therefore rejected even if a JSONL file is manually corrupted after engine generation.

## 5. Point-fetch market phase semantics

Stage 4 point-fetch is stateless and therefore does not have the previous snapshot/lifecycle hysteresis context required by `infer_market_phase_candidate()`.

The old behavior could incorrectly make every independently fetched post-entry point look like:

```text
marketPhaseCandidate = IGNITION
reason = FIRST_COMPLETE_OBSERVATION
```

This has been removed.

For `POINT_IN_TIME_FETCH` the contract is now:

```text
marketPhaseCandidate = null
marketPhase = null
phaseConfirmationCount = null
marketPhaseReasonCodes = [
  "MARKET_PHASE_TEMPORAL_CONTEXT_DEFERRED_TO_STAGE5"
]
```

The same reason is included in observation `qualityReasons` as semantic provenance; it does not downgrade otherwise complete market data to PARTIAL.

Timeline reuse still preserves the real legacy scanner phase fields that already existed at that exact symbol/time.

Stage 5 will sequentially replay temporal phase evolution on the ordered path.

## 6. T0 scanner eligibility provenance

Timeline reuse rows originate from an exact legacy `matchedResults` row. Such a row already passed the real scanner common gates, even though old timeline JSON did not persist internal-only `oiSampleCount`.

Therefore T0 timeline reuse no longer recomputes a false OI failure from incomplete internal metadata.

For an exact timeline matched result:

```json
{
  "passesPriceGate": true,
  "passesRvolGate": true,
  "passesNormalizedMoveGate": true,
  "oiWindowUsable": true,
  "passesCommonFilters": true,
  "rejectionReasons": [],
  "eligibilityProvenance": "LEGACY_MATCHED_RESULT"
}
```

Point-fetch rows remain descriptive recomputation and carry:

```text
eligibilityProvenance = RECOMPUTED_FROM_FEATURE_CORE
```

No lifecycle or scanner decision side effect is created.

## 7. missingFeatures provenance union

Timeline reuse remains PARTIAL because the legacy matched result did not persist the complete latest 15m OHLCV and several Stage-2 internal fields.

Top-level `missingFeatures` is now the deterministic union of:

1. Stage-2 `featureCore.missingFeatures`;
2. observation-level missing features;
3. artifact-level latest-bar missing fields.

Example T0 includes both:

```text
oiSampleCount
latestOpen
latestHigh
...
latestClosed15mBar.open
latestClosed15mBar.high
latestClosed15mBar.volume
latestClosed15mBar.quoteVolume
```

T0 remains intentionally PARTIAL; no extra T0 API request was added.

## Frozen example fixture v1.1

Directory remains:

`fixtures/post_entry_stage4_example_v1/`

Fixture semantic revision:

`post-entry-stage4-example-v1.1`

- lifecycle: `TESTUSDT-STAGE4`
- entry: `2026-08-05T16:30:00+00:00`
- 17 unique feature rows
- T0: `TIMELINE_REUSE`, PARTIAL
- T+15 ... T+240: 16 `POINT_IN_TIME_FETCH`, 16 COMPLETE
- 16 raw MarketStructure records
- final tracker: COMPLETED, 17/17 ACK
- feature-path bytes: 89,282; average ≈ 5,252 bytes/row
- raw-MS bytes: 43,408; average = 2,713 bytes/raw record

The raw MarketStructure fixture SHA is unchanged; feature-path/summary hashes changed only because the corrected research semantics are now frozen.

## Regression freezes

Stage 0 semantic hash:

`dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d`

Stage 1 PostEntry config hash:

`1329cce0f5fbe85e2140430b185a765eb924884fbacd9b1948ab010823e8af7d`

Stage 1 fixture SHA:

`08116b88f129fd27df70062a03c184f6354359d42e26622206d514a007e1a07a`

Stage 2 scanner parity fixture SHA:

`fa26dae347e1bb4dd0126f8e4b8aebfce2e618cd0b47b017d661375acd50ea9c`

Stage 3 tracker fixture SHA:

`8cecaca1d7d2becabb7859b2ddef4ea5067d84542306773b07cd09cdbe0126e8`

Stage 1 package core files remain byte-identical.

## Verification

Final source-tree results before packaging:

- Stage 4 tests: 60 / 60 PASS
- Stage 0–4 targeted: 216 / 216 PASS
- unittest full project: 787 / 787 PASS
- pytest (`PYTHONPATH=. pytest -q`): 833 passed + 202 subtests passed
- Python compile: 72 / 72 PASS

Final clean-package verification (pre-report-finalization run):

- SHA256SUMS: 472 / 472 PASS
- Stage 0–4 targeted: 216 / 216 PASS
- unittest full project: 787 / 787 PASS
- pytest: 833 passed + 202 subtests passed
- Python compile: 72 / 72 PASS

After these report lines are written, the manifest/ZIP are regenerated once more and the final archive is reverified.

## Production behavior

Legacy LONG trading/scanner behavior changed? **NO**.

Stage-4 research semantics changed? **YES, intentionally**:

- persisted data is validated more strictly;
- point-fetch phase no longer fabricates temporal `IGNITION` context;
- exact timeline matched rows use matched provenance for descriptive eligibility;
- missing-data provenance is more complete.

No API acquisition order, tail replay, tracker schedule, ACK transaction order, scoring, S/R/FVG mathematics or candidate rule was changed.

## Known limitations

1. T0 timeline reuse cannot reconstruct full latest 15m OHLCV without an extra request; it remains explicitly PARTIAL.
2. Existing historical funding helper uses point-in-time cutoff semantics but does not expose an explicit normalized funding observation timestamp.
3. Point-fetch market phase is intentionally deferred to Stage 5 because correct phase is temporal/stateful.
4. Stage 4 still contains no running MFE/MAE, giveback, temporal deltas, future labels or dynamic policy logic.

## Completion statement

Stage 4 v1.1 / Stage 4A hardening makes the Full Post-Entry Feature Path a safe input boundary for Stage 5: durable rows now revalidate current-time feature, identity, OHLCV and MarketStructure temporal contracts, while preserving legacy scanner isolation and all earlier frozen behavior.

---

# Stage 4 v1.2 / Stage 4B — Cross-Contract Integrity Hardening

## Additional blockers closed

1. Raw MarketStructure `status="GARBAGE"` is rejected; allowed values are only `AVAILABLE`, `PARTIAL`, `UNAVAILABLE`.
2. Future `pivot_time_ms` and FVG `createdFromAOpenTimeMs` / `createdFromBOpenTimeMs` / `createdFromCOpenTimeMs` are rejected alongside the previously guarded confirmation/mitigation timestamps.
3. `latestClosed15mBar` and FeatureSnapshotCore are cross-validated as one 15m candle. Divergent high/low/open/close or candle timestamps are rejected; bar close must equal `latestClose`, `analysisPrice`, and `currentPrice`.
4. Timeline T0 projection now treats `analysisPrice` as the canonical `latestClose` rather than trusting a potentially stale/synthetic breakout-observation close.
5. Persisted `thresholdMembership` is re-derived from `features.priceChange1hPct`; any boolean mismatch is rejected.
6. A `marketStructureRef` is no longer validated only for existence. Its raw record is projected again and the resulting compact summary must exactly equal the feature row's `marketStructureSummary`.

## Direct mutation verification

All of the following are rejected:

```text
raw status = GARBAGE
pivot_time_ms > analysisTimeMs
createdFromAOpenTimeMs > analysisTimeMs
createdFromBOpenTimeMs > analysisTimeMs
createdFromCOpenTimeMs > analysisTimeMs
latestClosed15mBar.high != features.latestHigh
latestClosed15mBar.close != features.analysisPrice
thresholdMembership != derivation(priceChange1hPct)
marketStructureSummary != projection(raw marketStructureRef)
```

## Latest source-tree verification

```text
Stage 4 tests:              63 / 63 PASS
Stage 0–4 targeted:       219 / 219 PASS
unittest full project:    790 / 790 PASS
python -m pytest:         836 passed + 213 subtests passed
Python compile:            72 / 72 PASS
```

Frozen references remain:

```text
Stage 0 semantic hash:
dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d

Stage 1 config hash:
1329cce0f5fbe85e2140430b185a765eb924884fbacd9b1948ab010823e8af7d

Stage 1 fixture SHA:
08116b88f129fd27df70062a03c184f6354359d42e26622206d514a007e1a07a

Stage 2 parity fixture SHA:
fa26dae347e1bb4dd0126f8e4b8aebfce2e618cd0b47b017d661375acd50ea9c

Stage 3 tracker fixture SHA:
8cecaca1d7d2becabb7859b2ddef4ea5067d84542306773b07cd09cdbe0126e8
```

Legacy scanner/filter/score/MarketStructure mathematics, tracker scheduling, tail replay and request ordering are unchanged.


## Stage 4 v1.2 clean-package verification

The clean staging tree used to build the final archive passed:

```text
SHA256SUMS:             472 / 472 PASS
Stage 0–4 targeted:     219 / 219 PASS
unittest full project:  790 / 790 PASS
python -m pytest:        836 passed + 213 subtests passed
Python compile:          72 / 72 PASS
```

The final archive is built only after removing test caches and regenerating the manifest.

---

# Stage 4 v1.3 / Stage 4C — Eligibility & Chronology Integrity Hardening

## Blockers closed

1. `scannerEligibilityAtTime` is now a strict persisted contract. Extra keys and invalid provenance are rejected. `passesCommonFilters` is rechecked as the conjunction of all four gate booleans, and rejection reasons must agree with the failed gate families. `LEGACY_MATCHED_RESULT` can only represent an actual all-gates-passed row.
2. Raw MarketStructure now validates internal event chronology, not only `<= analysisTimeMs`: pivot source precedes confirmation, zone confirmation precedes updates/events, and FVG source candles are ordered before `availableAtMs`.
3. Raw MarketStructure envelope metadata is typed: `qualityReasons` is `list[str]`; `error` is `str | null`.
4. Standalone `marketStructureSummary` validation now requires the complete compact schema for both 15m and 1h, including compact zone/FVG object shapes.

## Direct mutation verification

All are rejected:

```text
scannerEligibilityAtTime.passesCommonFilters flipped
eligibilityProvenance = GARBAGE
scannerEligibilityAtTime.extra = 123
false individual gates + passesCommonFilters = true
passesCommonFilters = true + rejectionReasons present
raw qualityReasons = "oops"
raw error = {"bad": 1}
pivot_time_ms > confirmed_at_ms
firstConfirmedAtMs > lastUpdatedAtMs
FVG A/B/C source order reversed
marketStructureSummary = {"status": "AVAILABLE"}
```

## Latest source-tree verification

```text
Stage 4 tests:              67 / 67 PASS
Stage 0–4 targeted:       223 / 223 PASS
unittest full project:    794 / 794 PASS
python -m pytest:         840 passed + 219 subtests passed
Python compile:            72 / 72 PASS
```

Frozen references remain unchanged:

```text
Stage 0 semantic hash:
dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d

Stage 1 fixture SHA:
08116b88f129fd27df70062a03c184f6354359d42e26622206d514a007e1a07a

Stage 2 parity fixture SHA:
fa26dae347e1bb4dd0126f8e4b8aebfce2e618cd0b47b017d661375acd50ea9c

Stage 3 tracker fixture SHA:
8cecaca1d7d2becabb7859b2ddef4ea5067d84542306773b07cd09cdbe0126e8

Stage 4 example feature fixture SHA:
c8542b2392cd9ab87a5f4e43e901c15857a00b160124016704a71f3ef997c4c4
```

Legacy LONG filters, WATCH/CONFIRMED, scores, MarketStructure mathematics, tracker scheduling, acquisition order, tail replay and artifact-before-ACK semantics are unchanged.

## Stage 4 v1.3 clean-staging verification

Base v1.2 archive ile hash diff sonucu yalnız aşağıdaki 8 dosya değişmiştir:

```text
CHANGELOG_POST_ENTRY_STAGE_4.md
IMPLEMENTATION_REPORT_POST_ENTRY_STAGE_4.md
TEST_REPORT_POST_ENTRY_STAGE_4.txt
docs/POST_ENTRY_04_Full_Feature_Path_Collector.md
post_entry_research/collector.py
post_entry_research/eligibility.py
post_entry_research/market_structure_snapshot.py
test_post_entry_stage4_hardening.py
```

Final archive öncesi temiz staging ağacı:

```text
SHA256SUMS:             472 / 472 PASS
Stage 0–4 targeted:     223 / 223 PASS
unittest full project:  794 / 794 PASS
python -m pytest:        840 passed + 219 subtests passed
Python compile:          72 / 72 PASS
```

Bu doğrulamadan sonra yalnız manifest hash'leri yeniden hesaplanıp archive oluşturulur; scanner/runtime semantiğine başka kod değişikliği yapılmaz.



---

# Stage 4 v1.4 / Stage 4D — Frozen Fixture Validation & Semantic Parity Fix

## Scope

This mini-fix is fixture/test/package-only. Runtime collector/scanner mathematics and acquisition semantics are unchanged.

The review found that the frozen Stage-4 example fixture had become stale relative to the current v1.3 durable validator: T0 persisted `latestClosed15mBar.close=100.0` and `analysisPrice/currentPrice=100.0`, but `features.latestClose=null`. Fresh timeline projection already produces `latestClose=100.0`, so runtime code did not need a behavioral change.

## Changed files in Stage 4D

Fixture/test:

- `fixtures/post_entry_stage4_example_v1/post_entry_feature_path.jsonl`
- `fixtures/post_entry_stage4_example_v1/post_entry_collection_summary.json`
- `fixtures/post_entry_stage4_example_v1/fixture_metadata.json`
- `test_post_entry_stage4_hardening.py`

Delivery documentation:

- `docs/POST_ENTRY_04_Full_Feature_Path_Collector.md`
- `CHANGELOG_POST_ENTRY_STAGE_4.md`
- `IMPLEMENTATION_REPORT_POST_ENTRY_STAGE_4.md`
- `TEST_REPORT_POST_ENTRY_STAGE_4.txt`
- `SHA256SUMS.txt`

No runtime module is modified by Stage 4D.

## Fixture regeneration result

Fixture revision:

```text
post-entry-stage4-example-v1.2
```

The deterministic lifecycle semantics remain:

```text
TESTUSDT-STAGE4
entry = 2026-08-05T16:30:00Z
17 unique snapshot rows
1 TIMELINE_REUSE (T0, PARTIAL)
16 POINT_IN_TIME_FETCH (COMPLETE)
16 raw MarketStructure rows
tracker COMPLETED
17/17 ACK
```

T0 was regenerated through the current v1.3 timeline projection + `_build_feature_row()` path. The semantic delta from the old frozen T0 is exactly:

```text
features.latestClose: null -> 100.0
features.missingFeatures: remove latestClose
top-level missingFeatures: remove latestClose and preserve current deterministic union ordering
```

The feature JSONL byte size therefore changed from 89282 to 89255 bytes. `post_entry_collection_summary.json` was updated to the current artifact-store truth:

```text
artifactBytes.featurePath = 89255
artifactBytes.marketStructureRaw = 43408
```

## T0 explicit invariant

Frozen T0 now asserts:

```text
latestClosed15mBar.close
== features.latestClose
== features.analysisPrice
== features.currentPrice

latestClosed15mBar.openTimeMs
== features.signalCandleOpenTime

latestClosed15mBar.closeTimeMs
== features.signalCandleCloseTime
```

T0 remains intentionally PARTIAL because timeline reuse still does not persist full raw OHLCV; no extra market request was added.

## Frozen fixture semantic validation

`test_realistic_stage4_example_fixture_is_frozen` no longer treats SHA/count stability as sufficient.

It now:

1. calls `validate_post_entry_feature_record()` for all 17 feature rows;
2. reopens the feature JSONL via `PostEntryFeatureArtifactStore(..., validator=...)`;
3. calls `validate_market_structure_raw_record()` for all 16 raw rows;
4. reopens raw JSONL via `PostEntryMarketStructureArtifactStore(..., validator=...)`;
5. resolves every non-null `marketStructureRef`;
6. rebuilds compact MarketStructure summary from raw data and requires exact equality;
7. explicitly freezes T0 price/time single-truth invariants;
8. still verifies tracker COMPLETED with 17 completed snapshot times.

This prevents an invalid-but-byte-stable research artifact from being accepted as a frozen Stage-5 input.

## Fixture file SHA revision

```text
post_entry_collection_progress.json
72bde579f0e8640a233194703e60eef05e5440cf0835d6c83266e9611b106372   (unchanged)

post_entry_collection_summary.json
88adba1602748c4468857de0e7b5fcc5829b18ee1ac252c4458be5994e0f017a   (changed)

post_entry_feature_path.jsonl
7e1ba8336d1ae0a8d104322998ad7f8250527b38e16341147f89a3f8932dad1c   (changed)

post_entry_market_structure_raw.jsonl
4043fb1cfed2be259191f86dba5dbef8eabd1bf987e9cabe21e4d87be69fdb31   (unchanged)

post_entry_tracker_state.json
9cdd6d4624a73f18342ad48de689dedf1c26fcc80ed9b5efc928c3beb02b041b   (unchanged)
```

## Runtime invariants

Byte-identical to Stage 4 v1.3:

```text
main.py
feature_snapshot.py
post_entry_research/collector.py
post_entry_research/eligibility.py
post_entry_research/market_structure_snapshot.py
post_entry_research/acquisition.py
post_entry_research/artifacts.py
post_entry_research/tracker.py
post_entry_research/scheduler.py
market_structure/*
tp_sl.py
mfe_path.py
candidate_variants.py
```

Therefore Stage 4D changes no legacy LONG filtering, WATCH/CONFIRMED, scores, MarketStructure mathematics, tracker schedule, tail replay, request ordering, or artifact-before-ACK runtime semantics.

## Source-tree verification

```text
Stage 4 tests:              67 / 67 PASS
Stage 0–4 targeted:       223 / 223 PASS
unittest full project:    794 / 794 PASS
python -m pytest:         840 passed + 252 subtests passed
Python compile:            72 / 72 PASS
```

Frozen references remain unchanged:

```text
Stage 0 semantic hash:
dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d

Stage 1 fixture SHA:
08116b88f129fd27df70062a03c184f6354359d42e26622206d514a007e1a07a

Stage 2 parity fixture SHA:
fa26dae347e1bb4dd0126f8e4b8aebfce2e618cd0b47b017d661375acd50ea9c

Stage 3 tracker fixture SHA:
8cecaca1d7d2becabb7859b2ddef4ea5067d84542306773b07cd09cdbe0126e8
```

## Clean-package verification

```text
SHA256SUMS:             472 / 472 PASS
Stage 0–4 targeted:     223 / 223 PASS
unittest full project:  794 / 794 PASS
python -m pytest:        840 passed + 252 subtests passed
Python compile:          72 / 72 PASS
Fixture smoke:           17 / 17 feature + 16 / 16 raw MS PASS
```

The packaged-fixture smoke test validates every frozen row and rechecks every non-null feature↔raw MarketStructure reference/summary relationship in the clean staging copy.

## Completion statement

Stage 4D does not alter collector runtime behavior. It brings the frozen Stage-4 example artifact into exact parity with the already-approved v1.3 durable contract and changes the freeze test from byte-only protection to byte + semantic + cross-artifact validation. Stage 5 may only consume the fixture after these validators pass.
