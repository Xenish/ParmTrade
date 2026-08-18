# Post-Entry Research V1.0.0 Release Notes

This release freezes the research infrastructure as `INFRASTRUCTURE_FREEZE`. Stage 7B canonical simulation reconciliation and Stage 8 leakage-safe analysis gates are included. No production decision behavior changed.

## PHASE 1 — UNIVERSAL 5M BASE (Engineering)

Canonical engineering status after independent PHASE 0 re-audit:

```text
PHASE_0_ENGINEERING = COMPLETE
PHASE_0_CODE_AUDIT = PASS
PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME
PHASE_1_ENGINEERING = ALLOWED
```

The M3 release gate remains intentionally external-runtime-only. No PHASE 1
change modifies the PHASE 0 Zstd codec/sealing implementation. Until M3 plus
paired M4 pass under an actual supported Python `zstandard` runtime with
`2 passed / 0 skipped`, the following remain blocked:

```text
ALL_ARTIFACT_SMOKE
24h integration run
4-day long run
pristine OOS
RESEARCH_ENGINEERING_COMPLETE_V1
```

PHASE 1 adds only the canonical causal `universal_5m/` base for the existing
Stage-4 lifecycle universe. It does not add a lifecycle engine, running-extrema
implementation, Binance provider, artifact framework, MarketPhase/S-R/Genesis
recalculation, reversal semantics, or future labels.

### PHASE 1 engineering completion

```text
PHASE_1_ENGINEERING_COMPLETE
PHASE_2_NOT_STARTED
```

Canonical Universal 5m contracts implemented in this phase:

```text
universe = exact Stage4 lifecycle IDs = exact eligible PostEntryTrackerRepository IDs
schedule = T0,T+5,...,T+240 (49 rows/lifecycle)
featureCutoffTimeMs = analysisTimeMs
canonical closed-bar boundary = openTimeMs + 300000
lookback = T0-65m
running extrema = existing running_state.py primitives only
native 5m OI/RVOL deltas = null + UNAVAILABLE reason
historical price gap => observed-path extrema; runningStateHistoryComplete remains false
artifact family = universal_5m/
```

Engineering tests use the existing Phase-0 test-only Zstd shim where artifact
sealing has to be exercised. Those results do **not** satisfy M3. The current
execution environment still raises `ModuleNotFoundError: zstandard` without the
test shim, therefore the canonical release gate remains:

```text
PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME
```

No `ALL_ARTIFACT_SMOKE`, 24h integration, 4-day long run, pristine OOS, or
`RESEARCH_ENGINEERING_COMPLETE_V1` claim is made by PHASE 1 engineering.

## PHASE 2 — CANONICAL MARKET CONTEXT (Engineering)

```text
PHASE_2_ENGINEERING = COMPLETE
PHASE_3_NOT_STARTED
PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME
```

PHASE 2 extends the existing `market_breadth.py` authority and the existing
`research_market_context/market_context_summary.jsonl` artifact. It does not
create a second market-context engine, historical-universe registry, Binance
provider, scanner Phase-1 replay, Genesis/S-R logic, Universal5m dependency, or
storage framework.

Canonical additions include scanner-authoritative funnel counts and crowding,
causal BTC/ETH return+RVOL context, active/liquid breadth and IQR dispersions,
15m/30m breadth acceleration, liquid-universe median-RVOL acceleration,
`datasetId + analysisTimeMs` row identity, latest-known causal context lookup,
and existing-reader/cache build observability.

Scanner funnel authority is frozen as:

```text
0 <= phase1PassedSymbols <= volumeCandidateSymbols <= activeSymbols
```

Missing scanner counts remain `null`, scanner-count quality becomes
`UNAVAILABLE`, and `candidateCrowdingRatePct` remains `null` without zero
imputation. Existing Genesis enrichment stays downstream; enriched lifecycle
promotion remains restricted to the pre-existing preregistered dataset roles.

The PHASE 0 external-runtime gate is unchanged. No ALL_ARTIFACT_SMOKE, 24h
integration, 4-day long run, pristine OOS, or RESEARCH_ENGINEERING_COMPLETE_V1
claim is permitted until M3 + paired M4 pass under actual supported Python
`zstandard` with `2 passed / 0 skipped`.

## PHASE 2 audit-fix hardening

Canonical market-context schema remains `1.0`; implementation/analysis patch versions are
`1.0.1-causal-15m` / `2.5.1`. Canonical completed-run generation now fails closed unless
`run_metadata.pointCount`, the derived 15m schedule, scanner timeline timestamps, and
`market_context_summary.jsonl` timestamps are exactly equal. Canonical row lookup validates
non-empty `datasetId`, deterministic `marketContextRowId`, and `analysisTimeMs` before causal
selection; `effectiveTimeMs` remains compatibility-only.

`activeUniverseOi` now participates in canonical root quality propagation. BTC/ETH partial or
unavailable context carries explicit reason codes, and active/liquid summaries persist
`price15mCoveragePct`.

`PRE_ENTRY_MARKET_CONTEXT` continues to generate core canonical market-context telemetry for
completed historical research roles, while all Genesis/pre-entry candidate/lifecycle binding
remains gated by `PRE_ENTRY_CONTEXT_DATASET_ROLES`. Telemetry-only roles do not persist or
promote Genesis/pre-entry binding artifacts.

`PHASE_0_RELEASE_GATE_M3=PENDING_EXTERNAL_RUNTIME` remains unchanged. PHASE 3 is not started.

---

## PHASE 3 — CANONICAL OUTCOME / FIRST-TOUCH LAYER

Status: `PHASE_3_ENGINEERING_COMPLETE` candidate pending independent audit.

Canonical research-only Y artifact:

```text
canonical_lifecycle_outcomes.jsonl
canonical_lifecycle_outcomes_summary.json
```

Authority remains the existing post-entry stack:

```text
15m = post_entry_feature_path (Stage4)
5m  = universal_5m/universal_5m_path
1m  = UNAVAILABLE in Phase3 V1
math = post_entry_research/label_math.py
orchestration = existing POST_ENTRY_STAGE_6 / future_labels.py
```

No new outcome engine, lifecycle selector, market-data fetch, Stage7 dependency,
or TP/SL ambiguity policy was introduced. 15m/5m results remain separate and
same-bar TP+SL is persisted as `AMBIGUOUS_SAME_BAR` with no intrabar ordering
inference.

Frozen Phase3 amendments are enforced:

```text
A1 exact tracker == Stage4 T0 == Universal5m T0 anchor equality
A2 metric-specific endpoint/excursion/threshold/barrier observability
A3 complete 3x5m vs 15m OHLC integrity
A4 cross-horizon MFE/MAE / threshold / barrier consistency
```

Release gate remains unchanged:

```text
PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME
```

Therefore ALL_ARTIFACT_SMOKE / 24h / 4-day / pristine OOS remain blocked until
the existing M3 + paired M4 Python-zstandard gate closes with `2 passed / 0 skipped`.

PHASE 4 has not started.

## PHASE 3 independent-audit A1 persisted-anchor hardening

Status: `PHASE_3_FIX_COMPLETE` / `PHASE_4_NOT_STARTED`.

- Canonical Phase3 durable loader now rebinds persisted outcome rows to authoritative `PostEntryTrackerRepository`, Stage4 T0, and Universal5m T0 anchors on every official read.
- The six horizon rows for each lifecycle must carry one exact lifecycle anchor (`lifecycleId`, `symbol`, `sourceDirection`, `entryTimeMs`, `entryPrice`) before authoritative source comparison.
- Persisted lifecycle universe must exactly equal Tracker == Stage4 == Universal5m; missing/extra lifecycle rows fail closed.
- `source15mArtifactSha256` and `source5mArtifactSha256` are revalidated against the currently loaded logical (uncompressed scientific) Stage4 and Universal5m artifact SHA values.
- `canonical_lifecycle_outcomes_summary.json` remains derived attestation only and cannot authorize tampered durable rows.
- A2 metric-specific observability, A3 cross-resolution OHLC integrity, and A4 horizon consistency semantics are unchanged.
- `PHASE_0_RELEASE_GATE_M3=PENDING_EXTERNAL_RUNTIME` remains unchanged.

## PHASE 4 — Q09 V1-TRIGGERED 1M MICRO BURST

Status: `PHASE_4_ENGINEERING_COMPLETE` candidate pending independent audit.

Phase4 remains causal-X only and event-scoped. It does not create a full-horizon
1m dataset and does not populate Phase3 `outcome1m`.

Canonical trigger state is frozen as:

```text
FRESH_REJECTION_PRE_FAILURE_UNWIND_V1
stateVersion = 1.0.0
```

The frozen state is projected only over validated Stage5 causal rows. The
per-row evaluator is tri-state (`TRIGGERED`, `NOT_TRIGGERED`, `NOT_EVALUABLE`).
An exact first touch exists only when the current row is `TRIGGERED` and every
prior Stage5 row is `NOT_TRIGGERED`; any prior `NOT_EVALUABLE` makes a later
observed trigger `V1_FIRST_TOUCH_UNRESOLVED` and no 1m burst is opened.
`profit_management_v1_triggers.jsonl` is event-only and contains exact positive
first-touch events only.

For every exact triggered lifecycle, the canonical micro path is exactly:

```text
[T*, T*+1m)   -> analysis T*+1
...
[T*+14m,T*+15m) -> analysis T*+15
```

with 15 persisted scheduled rows even when a 1m candle is unavailable. The
provider uses the existing Binance HTTP abstraction with `interval=1m` and the
exact source-open window `[T*, T*+15m)`; no nearest/rounding or full T0->T240
1m fetch is permitted.

Running state continues from the canonical Universal5m T* seed and reuses
`running_state.py`. Cadence-specific 5m `barsSince*` counters are not persisted
in the 1m artifact; age is timestamp-based. Complete 5x1m blocks are required to
match Universal5m OHLC, and complete T*+5/+10/+15 boundaries must match
Universal running MFE/MAE/peak/trough prices.

No 1m OI or MarketPhase engine exists. OI is latest-known causal OI projected
through Universal5m, while MarketPhase is latest-known Stage5 temporal phase.
Market context uses the existing Phase2 `latest_market_context_at_or_before()`
helper and Phase4 hard-fails when the canonical Phase2 materialized dependency
or its manifest/SHA validation is missing.

Canonical artifacts:

```text
profit_management_v1_triggers.jsonl
profit_management_v1_trigger_summary.json
micro_1m/v1_micro_1m_path.jsonl
micro_1m/v1_micro_1m_summary.json
```

Persisted loaders rebind to authoritative Stage4/Stage5/Universal/trigger and
market-context sources; summary files are derived attestations only. Existing
Storage 2.0, manifest schema, payload store and codec contracts are unchanged.

```text
PHASE_0_RELEASE_GATE_M3 = PENDING_EXTERNAL_RUNTIME
PHASE_5_NOT_STARTED
```

## PHASE 4 independent-audit B1/M1 hardening

Status: `PHASE_4_FIX_COMPLETE` / `PHASE_5_NOT_STARTED`.

- Causal-X forbidden-field detection is now case-insensitive for every recursive path segment. Frozen families `future*`, `remaining*`, `final*`, `postTouch*`, `preTouch*`, `peakLock*`, and `eventual*` are rejected regardless of capitalization.
- The official V1 micro durable loader now performs full deterministic semantic re-projection for all 15 persisted rows using persisted raw `closed1mBar` observations plus authoritative V1 trigger, Stage5, Universal5m, and Phase2 market-context sources.
- Producer and loader share the same pure per-trigger projection primitive; no second running-state, return, flow, OI, phase, or context math was introduced.
- Re-projection covers trigger path identity, price/returns, all running-state rows, taker/flow cumulatives, latest-known OI, latest-known Stage5 phase, Phase2 market context, and family quality/missingness metadata.
- Persisted raw 1m bars are re-normalized and revalidated against the exact 15-row clock and existing 1m↔5m OHLC integrity before derived semantic comparison.
- Coordinated row + summary tampering cannot bypass authoritative re-projection; summary remains derived attestation only.
- A1–A7 Phase4 production semantics are unchanged.
- `PHASE_0_RELEASE_GATE_M3=PENDING_EXTERNAL_RUNTIME` remains unchanged.

## PHASE 5 — EXECUTION-AWARE FUTURE / Y LABELS

Status: `PHASE_5_ENGINEERING_COMPLETE` candidate.

- Added a Y-only frozen `PEAK_FRACTION_PROTECT_50_V2` evaluator over validated V1 triggers, Phase4 1m micro X, Stage5 and Universal5m.
- Frozen policy semantics: `lockedReturnPct = 0.50 * Stage5(T*).runningMfePct`; LONG protection price is projected from lifecycle entry price; action is effective at the next actual source-bar open and never replays the pre-T* decision bar.
- Hybrid source schedule is exact: Phase4 1m `[T*,T*+15m)` then Universal5m `[T*+15m,T0+240m)`, with no overlap, resampling, network request, or 5m backfill of missing 1m intervals.
- Added hybrid `preTouchObservationCount`, `preTouchMicroObservationCount`, complete-price and complete-flow counts with intrabar `boundary <= touchBarOpen` and gap-open strict-before semantics.
- Added explicit decision/effective clocks, Stage5/Universal decision-price integrity, protection-not-marketable-at-decision invariant, T*=T240 zero-window semantics, V1-decision-anchored remaining excursion and entry-relative HOLD_TO_T240 endpoint.
- Added explicit `staticPolicyOutcome` (`quality`, `exitReason`, `exitObservedAtMs`, `executionPrice`, `grossReturnPct`, `touchMode`). Costs/slippage/funding are intentionally absent.
- Ratchet and post-touch families remain deferred/unresolved; no policy semantics were invented.
- New artifact: `micro_1m/v1_micro_execution_labels.jsonl` + summary, stored through `_JsonlIdentityStore`, categorized as `FUTURE_LABELS`, resolver/sealing compatible, and durable-reprojected from authoritative sources on re-read.
- Artifact Catalog implementation version: `1.1.3`; layout/manifest/Storage 2.0/codec contracts unchanged.
- `PHASE_0_RELEASE_GATE_M3=PENDING_EXTERNAL_RUNTIME` remains unchanged.

### PHASE 5 M1 — Frozen HOLD_TO_T240 comparator persistence

- Added required top-level `holdToT240EntryReturnPct` to the Phase5 execution-label record.
- Exact semantics: entry-relative return to the exact T0+240 endpoint; it is canonical-equal to `holdToT240Endpoint.grossReturnPct` when that endpoint is COMPLETE and `null` otherwise.
- This remains distinct from `remainingFromV1Decision.closeReturnPct`, whose reference price is the V1 decision price.
- Phase5 execution-label schema version bumped `1.0 -> 1.1`; engine and label-definition versions are unchanged because PeakLock50 policy semantics did not change.
- Durable official loader reprojects the scalar through the existing pure Phase5 builder; coordinated row+summary tampering cannot bypass authoritative source validation.

## PHASE 6 — Stage7 Micro Execution / Cancel Semantics (2026-08-17)

- Existing Stage7 execution core remains the sole execution authority; legacy 15m and the new `MICRO_EXECUTION_SCHEDULE_V3` source adapter share the same interval chronology/fill core.
- Added generic `CANCEL_LONG_STOP` action and durable `ORDER_CANCELLED` event in the existing Stage7 event journal. `SET_LONG_STOP` remains atomic replacement; cancellation removes the active stop.
- Active LONG stop identity is exposed read-only in causal `PolicyObservation.executionState` as `activeLongStopOrderId`, `activeLongStopPrice`, and `activeLongStopOriginDecisionId`. No Phase5/Y fields are admitted.
- Resting order IDs are deterministic and reconstructible from persisted lifecycle/decision/action provenance; `ORDER_CANCELLED` binds exact `actionId`, `orderId`, and `requestedOrderId`.
- Missing execution interval under active stop/TP risk is terminal `PARTIAL` with `executionResolvedThroughMs` and `unresolvedReason=ACTIVE_RESTING_RISK_MISSING_INTERVAL`. Exact execution does not resume after the ambiguity. With no active resting risk, a queued new SET may wait for the next actual source-bar open.
- Same-boundary chronology preserves existing Stage7 authority: queued order update/cancel becomes effective first, then gap-open marketability, then intrabar execution. A stop filled in an earlier interval always wins and cannot be cancelled retroactively.
- Added `MICRO_EXECUTION_SCHEDULE_V3`: canonical Stage5 V1 T* initial decision anchor, Phase4 15x1m source intervals, then Universal5m from `[T*+15,T*+20)` onward. No T*+15 duplicate policy observation, no 1m→5m backfill, no network.
- Versioning follows actual persisted shape: unchanged legacy Stage7 remains schema `1.0` / engine `1.0-research`; micro/CANCEL extended simulations use schema `1.1` / engine `1.1-research`. Top-level event shape remains the existing extensible event contract. Legacy frozen NoOp simulation/events remain byte-equivalent.
- Phase5 Y remains runtime-isolated; no automatic Q09 micro policy is introduced. PHASE 7 is not started.
- `PHASE_0_RELEASE_GATE_M3=PENDING_EXTERNAL_RUNTIME` remains unchanged.

### PHASE 6 independent-audit M1–M3 hardening

- Extended Stage7 resting-order identity is now simulation-scoped: authoritative producer/replay IDs include durable `simulationId` in addition to lifecycle/action/order-type provenance. Same simulation+decisions reconstruct the same ID; different simulations cannot collide. The optional legacy helper branch remains available only for explicit compatibility callers; producer/replay paths always use simulation-scoped identity.
- Legacy 15m `ORDER_CANCELLED` durable validation now binds `effectiveSourceObservationId` and `sourceResolution` to the exact next actual Stage4 15m source observation through the same canonical effective-source provenance primitive used by the producer.
- Event-level version semantics are fail-closed: `ORDER_CANCELLED` requires `1.1 / 1.1-research`; legacy `1.0` POLICY_DECISION cannot contain extended source provenance; extended `1.1` POLICY_DECISION requires `sourceObservationId`, `sourceResolution`, and `featureCutoffTimeMs`.
- A1 active-order causal observability and A3 terminal-PARTIAL semantics are unchanged. Legacy no-CANCEL/no-micro Stage7 artifacts remain `1.0 / 1.0-research` and frozen legacy fixture/TPSL regressions remain PASS.
- Phase5 Y remains runtime-isolated and PHASE 7 is not started.
- `PHASE_0_RELEASE_GATE_M3=PENDING_EXTERNAL_RUNTIME` remains unchanged.

## PHASE 7 — Q10 Native Reversal Completeness

Status: `PHASE_7_ENGINEERING_COMPLETE` candidate / `PHASE_8_NOT_STARTED`.

- Character Reversal V0.2 remains the sole 15m state authority; EXPANSION, DECELERATION, FAST_GIVEBACK, PARTIAL/reset and entry semantics are unchanged.
- Added native Q10 completeness artifacts under `reversal_native/`: canonical uncovered 5m tail schedule, causal reversal X, and separate future short-outcome Y. Existing `_JsonlIdentityStore`, Artifact Catalog/resolver/sealing and Binance abstraction are reused.
- Frozen no-stall FRONT_RUN is projected only while authoritative V0.2 is DECELERATION. Exact scan clock is `[episodeTime, episodeTime+5m)` first, so `firstEligible5mCloseBoundaryMs = episodeTime + 5m`; prefix gaps are `NOT_EVALUABLE`, not negative triggers.
- FRONT_RUN giveback math reuses the existing `_build_path_row()` running-peak/current-close primitives and the existing frozen `qualifies_front_run_no_stall()` predicate. No second giveback/running-state formula was introduced.
- Universal5m is the source authority for covered boundaries. Required source is the union of causal FRONT_RUN scan boundaries and every resolved entry's frozen 120m outcome horizon; only uncovered coalesced ranges may hit the existing 5m provider.
- Uncovered tail identity is `datasetId + symbol + closeBoundaryMs`. Tail rows are de-duplicated across episodes and persist required missing provider boundaries explicitly as `closed5mBar=null / UNAVAILABLE`, preventing silent-drop ambiguity on durable re-read.
- Stable `q10EntryId` excludes floating entry price and uses episode identity, entry family, source observation ID and entry time. Entry price remains an authoritative source-derived attribute and is checked by durable reprojection.
- Existing short-outcome math is reused with independent 15/30/60/120 horizon observability. A later gap can leave earlier horizons COMPLETE while the later horizon is DATA_UNAVAILABLE/PARTIAL-equivalent.
- FRONT_RUN and 15m FAST_GIVEBACK remain separate causal families; frozen historical selection prefers FRONT_RUN only when it occurs strictly before V0.2 fallback. Same-time/later FRONT_RUN leaves V0.2 fallback selected.
- MarketPhase uses latest-known Stage5; market context uses the existing Phase2 lookup; OI remains latest-known causal. No synthetic OI, new phase/context engine, BTC blocker, EARLY/MATURE enforcement, upper-wick FRONT_RUN filter or ExtremeRisk enforcement was introduced.
- Genesis/SR provenance remains `DEFER_TO_PHASE_8`.
- Official causal and Y loaders deterministically reproject from authoritative sources; summary files are attestations only.
- `PHASE_0_RELEASE_GATE_M3=PENDING_EXTERNAL_RUNTIME` remains unchanged.

## PHASE 7 targeted fix — M1/M2 (2026-08-18)

Independent PHASE 7 audit M1/M2 fixes, minimum scope:

- `entry5mGeometry.rangeAbs` is now persisted directly from the existing `_geometry()` primitive (`high - low`). Zero-range candles persist `rangeAbs = 0` while range-normalized geometry remains `null / PARTIAL / ZERO_RANGE`.
- Q10 causal validation requires the frozen geometry field set including `rangeAbs`; official durable replay still source-reprojects the complete causal row from authoritative raw 5m OHLC and rejects coordinated row + summary rebound tampering.
- `qualityByFamily.marketContext` now propagates the exact canonical Phase2 market-context source quality (`COMPLETE`, `PARTIAL`, or `UNAVAILABLE`) instead of being promoted to `COMPLETE` whenever a row exists.
- Non-COMPLETE selected market context emits the existing deterministic `MARKET_CONTEXT_<QUALITY>` reason exactly once; no new quality heuristic was introduced.
- No Q10 trigger, threshold, entry-ordering, outcome, V0.2, micro-STALLED, Genesis/SR, Phase8, or provider semantics changed.
- `Q10_CAUSAL_SCHEMA_VERSION` remains `1.0`: PHASE 7 had not reached canonical closure, so this fix completes the intended v1 native causal contract rather than introducing a post-release schema revision.
- `PHASE_0_RELEASE_GATE_M3=PENDING_EXTERNAL_RUNTIME` remains unchanged.

## PHASE 8 — Genesis / S/R provenance completeness

- Added provenance-only `structural_provenance/genesis_sr_bindings.jsonl` sidecar.
- Genesis authority remains `GENESIS_V1` T0 candidate-context source; applicability is taken from the canonical Phase2 `preEntryBindingEnabled` manifest contract.
- Added a complete Genesis semantic manifest/spec hash derived from the classifier's existing required features, thresholds, comparison operators, state IDs/priority, missing-input semantics and classifier version. Classifier semantics are unchanged.
- Stage4 is the sole structural-decision source. Later Stage5/Universal5m/Phase4/Q10 consumers bind the exact latest Stage4 row at-or-before their cutoff, including PARTIAL/UNAVAILABLE rows; they never reselect support or rerun target-aware logic.
- TP2 and TP3 target-aware provenance bind the exact Stage4 payload/ref separately. No new room score, resistance selector, S/R engine, RoleLifecycle enforcement or policy was introduced.
- Consumer binding universes are exact-set validated and durable re-read fully reprojects provenance from authoritative sources; summaries are attestation only.
- Recursive future/Y guard is case-insensitive and semantic-family-specific; legitimate `postEntry...` provenance names remain causal-legal while `postTouch*`, `postEntryEventual*`, future/final/eventual/remaining and TP/SL-first labels are forbidden.
- Phase8 performs zero market-data requests. Phase9 cost/fee/slippage/funding work is not started.

## PHASE 8 targeted corrected-support provenance fix (2026-08-18)

- Durable role-policy observations now persist the selector decision telemetry already produced at source time: selected timeframe/distance/signed-distance/inside-zone, candidate count, selector outcome, and selector semantic identity in addition to existing support/kernel/policy provenance.
- Added telemetry-only `role-policy-observation-v1.1.0` source-event schema identity. Legacy role-policy rows remain readable; they are fail-closed for current COMPLETE corrected-support provenance when required v1.1 telemetry is absent.
- Phase8 no longer fills missing selector version/hash from current runtime constants. Runtime constants are verification-only; the durable source event remains authoritative for what was selected then.
- Added exact `correctedSupport` source-bound provenance with explicit `NO_APPLICABLE_SUPPORT` COMPLETE semantics distinct from missing-source UNAVAILABLE/PARTIAL semantics.
- Structural provenance persisted shape/binding definition bumped `1.0 -> 1.1`; provenance engine remains `1.0-provenance-only`. Selector, kernel and role-policy semantic identities are unchanged.
- Official loader reprojects corrected-support from the durable source and rejects both coordinated Phase8-row+summary rebound tampering and source-side selector provenance tampering.
- Phase8 regression suite: 22/22 PASS; role-policy core: 62/62 PASS. No Phase9 work started.
- `PHASE_0_RELEASE_GATE_M3=PENDING_EXTERNAL_RUNTIME` remains unchanged.
