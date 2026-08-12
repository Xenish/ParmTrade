# Changelog — Post-Entry Stage 5: Running State, MFE/MAE, Giveback & Temporal Deltas

## Added

- `post_entry_research/derived_config.py`
  - Stage-5 schema/engine version contract.
  - deterministic delta-window config and SHA-256 config hash.
- `post_entry_research/running_state.py`
  - T0 entry-anchor initialization.
  - causal LONG running MFE/MAE, running peak/trough, current return and giveback.
  - no fabricated intrabar event timestamp; only observation time and candle boundaries are stored.
- `post_entry_research/deltas.py`
  - exact-time 15m/30m/60m numeric deltas.
  - no forward-fill and no fake numeric defaults.
- `post_entry_research/transitions.py`
  - categorical feature/scanner/MarketStructure transitions.
  - raw MarketStructure active zone/FVG set diffs without embedding full raw structures in derived rows.
- `post_entry_research/derived_artifacts.py`
  - deterministic/idempotent derived JSONL store and atomic summary write.
- `post_entry_research/derived.py`
  - Stage-4 durable input revalidation/reconciliation.
  - lifecycle grouping and causal derived-path build.
  - Stage-5 record and lifecycle-sequence validators.
  - deterministic rebuild, input-hash binding and summary validation.
- `post_entry_phase_adapter.py`
  - dependency-injected adapter that reuses the existing production MarketPhase inference/hysteresis helpers.
  - no market acquisition or scanner/lifecycle mutation.
- `post_entry_stage5.py`
  - explicit offline Stage-5 artifact build CLI.
- `fixtures/post_entry_stage5_derived_v1/`
  - frozen 17-row derived-path fixture bound to the approved Stage-4 v1.4 source artifact hashes.
- Stage-5 test modules for config, running state, deltas/transitions, market-phase replay, integration and frozen-fixture validation.

## Changed

- `test_post_entry_stage2.py`
  - later-stage scope guard now protects dependency direction instead of asserting that legitimate Stage-5 files can never exist.
- `test_post_entry_stage3_regression.py`
  - Stage-3 isolation guard now verifies tracker/scheduler/state-store/registration do not import Stage-5 modules, while allowing Stage-5 files to exist elsewhere in the project.

## Preserved

- Stage-4 feature path and raw MarketStructure artifacts are byte-identical.
- Stage-0 semantic baseline.
- Stage-1 domain/config/identity fixture.
- Stage-2 scanner/output/request parity fixture.
- Stage-3 tracker fixture and resume semantics.
- Legacy LONG scanner eligibility, WATCH/CONFIRMED, scoring, opportunityType, accepted marketPhase behavior and candidate variants.
- MarketStructure V1.1 S/R/FVG mathematics.
- Existing MFE/MAE, TP/SL and backtest behavior.
- No Stage-5 market API/network acquisition path is introduced.

## Stage-5 semantics

- T0 is an entry anchor: MFE=0, MAE=0, peak/trough=entryPrice; the pre-entry signal candle high/low is not included in excursion.
- T+15 onward uses the newly closed 15m bar high/low.
- Running MFE is monotonic non-decreasing; running MAE is monotonic non-increasing.
- Giveback is `runningMfePct - currentReturnPct`; `givebackRatio` is intentionally not capped at 1.
- Delta windows are resolved by exact historical timestamp, never positional forward-fill.
- Missing OI or another numeric feature produces a null delta rather than zero.
- MarketPhase initializes from the legacy T0 truth and thereafter replays the existing production state machine using only past/current snapshots.
- Stage-5 derived rows contain running/history-derived values but no future labels, future peak, remaining MFE/MAE, reversal-short outcome or TP/SL outcome.

## Known limitations

1. Stage-5 is an explicit offline derived pass; it is intentionally not mixed into the normal historical scanner loop.
2. A lifecycle with a missing scheduled Stage-4 row can still be best-effort derived from observations that exist, but missing post-entry history permanently marks running-state causal completeness `PARTIAL`; exact-window deltas are null and no hidden interpolation occurs.
3. The frozen Stage-4 example has only a small synthetic excursion, so final MFE/MAE regression parity is also tested on dedicated deterministic paths against both existing excursion engines.
4. Future outcome/remaining-upside/reversal-short labels remain Stage 6 work.

## Stage 5A — Causal Completeness & Derived Contract Hardening

### Fixed

- Running-state causal completeness is now explicit and sticky via `runningStateHistoryComplete`.
  - a missing post-entry scheduled bar permanently makes subsequent running-state quality `PARTIAL`;
  - `RUNNING_STATE_HISTORY_INCOMPLETE` persists through the lifecycle;
  - the observed MFE/MAE values remain best-effort and are never mislabeled as exact after a gap.
- MarketPhase replay causal completeness is now explicit via `marketPhaseHistoryComplete`.
  - missing T0 no longer fabricates `IGNITION` or claims legacy initialization;
  - T0-missing paths remain null/partial with `MISSING_T0_MARKET_PHASE_STATE`;
  - middle snapshot gaps keep best-effort replay `PARTIAL` with persistent `MARKET_PHASE_HISTORY_GAP`.
- Raw S/R set-diff now treats only `supports ∪ resistances` as active zones; historical/broken entries in `zones` are not falsely retained as active.
- Stage-5 future-label guard is prefix-aware and now rejects `finalPeak*`, `shortMfe*`, `shortMae*`, `longExitLabel*`, `flipLabel*`, `shortOpportunity*`, and `flipOpportunity*` while continuing to allow legitimate Binance `futures*` keys.
- Persisted Stage-5 `derivedQuality`, overall `dataQuality`, and `missingDerivedFeatures` are re-derived and exact-compared during validation.
- Temporal MarketPhase candidate/phase values are restricted to the production phase enum family or null.
- Unavailable transition records must carry null semantic payloads and an unavailable raw-set-diff contract.

### Version

- `POST_ENTRY_DERIVED_SCHEMA_VERSION`: `1.0` → `1.1`
- `POST_ENTRY_DERIVED_ENGINE_VERSION`: `1.0-shadow` → `1.1-shadow`
- frozen Stage-5 fixture revision: `post-entry-stage5-derived-v1.1`

### Preserved

- Running MFE/MAE mathematics are unchanged.
- Stage-4 feature/raw artifacts are byte-identical.
- Legacy LONG scanner/request behavior is unchanged.
- MarketStructure V1.1 mathematics are unchanged.
- Stage-5 remains a zero-market-API offline pass.


## Stage 5B — Persisted MarketPhase & Transition Type Contract Hardening

### Fixed

- `temporalMarketPhase.quality=COMPLETE` now requires a complete causal history plus non-null valid `phase`, `candidate`, and non-negative integer `confirmationCount`.
- Transition `from`/`to` values are type constrained by domain: categorical transitions use `str | null`; inside-state transitions use `bool | null`.
- Mapping/list payloads can no longer be smuggled into transition endpoints, closing a persisted future/result leakage path.

### Preserved

- Stage-5 schema/engine versions remain `1.1` / `1.1-shadow`; output schema and frozen fixture bytes are unchanged.
- Running MFE/MAE, giveback, delta, MarketPhase replay and active-set mathematics are unchanged.
- Stage-0–4 runtime files and frozen artifacts are unchanged.


## Stage 5C — MarketPhase Version Metadata Contract Hardening

### Fixed

- Persisted `temporalMarketPhase.marketPhaseVersion` must be a non-empty, non-whitespace string whenever present.
- `temporalMarketPhase.quality=COMPLETE` now requires `marketPhaseVersion` to be present and non-empty.
- PARTIAL missing-T0/history-gap semantics remain unchanged and may carry a null version where the phase state is unavailable.

### Preserved

- Stage-5 builder output and frozen derived fixture bytes are unchanged.
- Derived schema/engine versions remain `1.1` / `1.1-shadow`.
- Running MFE/MAE, giveback, deltas, MarketPhase replay and Stage-0–4 runtime behavior are unchanged.
