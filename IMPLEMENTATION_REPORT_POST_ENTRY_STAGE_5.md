# Implementation Report — Post-Entry Stage 5
## Running State, MFE/MAE, Giveback & Temporal Deltas

## Result

Post-Entry Stage 5 has been implemented as a separate offline, artifact-derived layer on top of the approved Stage-4 v1.4 durable current-time path.

The Stage-4 feature path and raw MarketStructure artifacts are not overwritten. Stage 5 produces a new joinable artifact keyed by the same `pathSnapshotId`:

```text
post_entry_derived_path.jsonl
post_entry_derived_summary.json
```

The implementation is causal: a row at time T uses only Stage-4 observations from T0 through T. No future outcome, final peak, remaining MFE/MAE, future giveback or reversal-short label is read or emitted.

Stage 5 performs zero market API acquisition. It is intentionally not inserted into the normal scanner point loop.

## Added files

Core Stage-5 implementation:

- `post_entry_research/derived_config.py`
- `post_entry_research/running_state.py`
- `post_entry_research/deltas.py`
- `post_entry_research/transitions.py`
- `post_entry_research/derived_artifacts.py`
- `post_entry_research/derived.py`
- `post_entry_phase_adapter.py`
- `post_entry_stage5.py`

Tests:

- `test_post_entry_stage5_config.py`
- `test_post_entry_stage5_running.py`
- `test_post_entry_stage5_deltas.py`
- `test_post_entry_stage5_phase.py`
- `test_post_entry_stage5_integration.py`
- `test_post_entry_stage5_fixture.py`

Frozen derived fixture:

- `fixtures/post_entry_stage5_derived_v1/post_entry_derived_path.jsonl`
- `fixtures/post_entry_stage5_derived_v1/post_entry_derived_summary.json`
- `fixtures/post_entry_stage5_derived_v1/fixture_metadata.json`

Documentation/delivery:

- `docs/POST_ENTRY_05_Running_State_Temporal_Deltas.md`
- `CHANGELOG_POST_ENTRY_STAGE_5.md`
- `IMPLEMENTATION_REPORT_POST_ENTRY_STAGE_5.md`
- `TEST_REPORT_POST_ENTRY_STAGE_5.txt`
- `FINAL_MFE_MAE_PARITY_REPORT_POST_ENTRY_STAGE_5.txt`

## Existing test files adjusted for stage progression

Two old scope assertions were updated:

- `test_post_entry_stage2.py`
- `test_post_entry_stage3_regression.py`

They previously asserted that `running_state.py` / `deltas.py` must not exist anywhere in the repository, which was correct before Stage 5 but contradicts the approved Stage-5 plan.

They now preserve the real invariant:

- Stage-2 `feature_snapshot.py` must not import Stage-5/post-entry sequence modules.
- Stage-3 tracker/scheduler/state-store/registration must not reverse-depend on Stage-5 derived modules.
- Stage-6 labels and Stage-7 policy modules remain absent.

No Stage-0/1/2/3/4 production behavior was changed by this test-scope update.

## Public classes/functions

### `post_entry_research/derived_config.py`

- `PostEntryDerivedConfig`
- `post_entry_derived_config_hash`

Default:

```text
intervalMinutes    = 15
deltaWindows       = [15, 30, 60]
schemaVersion      = 1.1
engineVersion      = 1.1-shadow
configHash         = 840e66a84800dfae160f580291108cf76d886fda68a4639f410902460c3927db
```

### `post_entry_research/running_state.py`

- `initialize_running_state`
- `advance_running_state`

### `post_entry_research/deltas.py`

- `extract_numeric_delta_values`
- `build_delta_window`
- `build_numeric_deltas`

### `post_entry_research/transitions.py`

- `extract_raw_active_sets`
- `build_transitions`

### `post_entry_research/derived_artifacts.py`

- `PostEntryDerivedArtifactStore`
- `sha256_file`
- `write_json_atomic`

### `post_entry_research/derived.py`

- `MarketPhaseReplayAdapter`
- `PostEntryDerivedIntegrityError`
- `find_forbidden_derived_paths`
- `load_and_validate_stage4_inputs`
- `build_post_entry_derived_rows`
- `validate_post_entry_derived_record`
- `validate_lifecycle_derived_sequence`
- `run_post_entry_derived_pass`
- `validate_post_entry_derived_summary`
- `load_and_validate_stage5_outputs`

### `post_entry_phase_adapter.py`

- `MainMarketPhaseReplayAdapter`

### `post_entry_stage5.py`

- `build_stage5_derived_artifacts`
- `main_cli`

## 1. Stage-4 immutable input boundary

Before any derived state is calculated, Stage 5 reopens:

```text
post_entry_feature_path.jsonl
post_entry_market_structure_raw.jsonl
```

through the approved Stage-4 durable validators and cross-artifact reconciliation.

This means Stage 5 does not trust merely parseable JSON. Corrupt Stage-4 feature values, identity fields, OHLCV, eligibility, MarketStructure chronology or compact-summary/raw divergence hard-fail before derived math starts.

The approved frozen Stage-4 input hashes remain:

```text
feature path:
7e1ba8336d1ae0a8d104322998ad7f8250527b38e16341147f89a3f8932dad1c

raw MarketStructure:
4043fb1cfed2be259191f86dba5dbef8eabd1bf987e9cabe21e4d87be69fdb31
```

## 2. T0 entry-anchor semantics

T0 is not an excursion bar.

```text
currentReturnPct          = 0
runningMfePct             = 0
runningMaePct             = 0
runningPeakPrice          = entryPrice
runningTroughPrice        = entryPrice
runningPeakSource         = ENTRY_ANCHOR
runningTroughSource       = ENTRY_ANCHOR
runningPeakObservedAtMs   = entryTimeMs
runningTroughObservedAtMs = entryTimeMs
giveback                  = 0
givebackRatio             = null
newRunningHighThisBar     = false
newRunningLowThisBar      = false
```

The T0 signal candle closed before entry and its high/low is deliberately excluded from the post-entry excursion path.

## 3. T+15 onward running MFE/MAE

For each post-entry closed bar:

```text
favorableReturn = (bar.high / entryPrice - 1) * 100
adverseReturn   = (bar.low / entryPrice - 1) * 100

runningMfePct = max(previousMfe, favorableReturn, 0)
runningMaePct = min(previousMae, adverseReturn, 0)
```

Strict inequalities determine new running highs/lows.

The implementation stores only the observation time when the extreme became known plus source candle boundaries. No fake exact intrabar second is generated.

## 4. Current return and giveback

```text
currentReturnPct = (analysisPrice / entryPrice - 1) * 100
givebackFromPeakPctPoints = runningMfePct - currentReturnPct
```

When MFE > 0:

```text
givebackRatio       = giveback / runningMfePct
givebackRelativePct = givebackRatio * 100
peakRetentionRatio  = currentReturnPct / runningMfePct
```

`givebackRatio > 1` is valid and not clamped.

## 5. Running-state sequence validation

`validate_lifecycle_derived_sequence()` protects lifecycle chronology and running extrema:

- unique/sorted lifecycle time points,
- T0 entry anchor,
- non-decreasing MFE,
- non-increasing MAE,
- non-decreasing peak price,
- non-increasing trough price,
- consistent new-high/new-low flags,
- exact delta source times,
- no MarketPhase first-observation reset after T0.

Mutation tests explicitly reject decreasing running MFE, improving running MAE and wrong giveback formulas.

## 6. Exact-time temporal deltas

The default windows are 15m, 30m and 60m.

Stage 5 resolves each source by exact timestamp:

```text
targetTime = analysisTimeMs - windowMinutes * 60_000
```

No array-position assumption and no forward-fill is used.

If the target snapshot does not exist:

```text
available = false
missingReason = MISSING_EXACT_PRIOR_SNAPSHOT
```

Numeric delta families include:

- price change / normalized move,
- RVOL / breakout candle RVOL,
- taker shares and CVD,
- OI change and funding,
- EMA distance,
- legacy/opportunity/setup/risk/confidence scores,
- 15m and 1h support/resistance ATR distances.

If either side is non-numeric/unavailable, the delta is null rather than zero.

## 7. Scanner / S-R / FVG transitions

The derived `transitions` section compares only the immediate previous scheduled observation and contains causal primitives such as:

- trend/setup/opportunity change,
- price/RVOL/normalized/OI gate change,
- common eligibility lost/regained,
- MarketStructure status/state change,
- inside bullish/bearish FVG change.

Raw MarketStructure active ID sets are diffed to expose compact added/removed/persisted zone/FVG identity events. Full raw structures are not copied into Stage-5 rows.

## 8. Temporal MarketPhase replay

Stage-4 point-fetch intentionally stores accepted/candidate phase as deferred/null. Stage 5 has sequence context and therefore reconstructs it here.

Implementation:

1. T0 initializes from the actual legacy timeline `marketPhase`, candidate, confirmation count and reason codes.
2. T+15 onward calls the existing production `infer_market_phase_candidate()` and accepted-phase transition/hysteresis helpers through `MainMarketPhaseReplayAdapter`.
3. Only previous derived phase state and the current Stage-4 feature row are visible.
4. No point after T0 may reset itself with `FIRST_COMPLETE_OBSERVATION`.
5. PARTIAL rows preserve accepted phase rather than forcing an invalid transition.

The `post_entry_research` package still does not import `main.py`; the top-level adapter provides the dependency direction explicitly.

## 9. Derived artifact validation and determinism

`validate_post_entry_derived_record()` checks:

- Stage-1-compatible identity,
- current-return formula,
- running extrema/formulas/times,
- delta window shapes and finite numeric safety,
- transition contract,
- temporal MarketPhase contract,
- future-label exclusion.

The Stage-5 future guard intentionally permits causal names such as `runningMfe`, `runningMae` and `giveback`, while continuing to reject:

```text
future*
remaining*
finalPeak*
shortMfe
shortMae
longExitLabel
flipLabel
```

Derived JSONL is idempotent:

- same ID/same payload → already written,
- same ID/different payload → hard error.

A rebuild from identical input produces the same JSONL hash.

## 10. Input hash binding

`post_entry_derived_summary.json` records the exact Stage-4 source SHA values plus the derived artifact SHA.

Frozen Stage-5 values:

```text
inputFeatureArtifactSha256:
7e1ba8336d1ae0a8d104322998ad7f8250527b38e16341147f89a3f8932dad1c

inputMarketStructureArtifactSha256:
4043fb1cfed2be259191f86dba5dbef8eabd1bf987e9cabe21e4d87be69fdb31

derivedArtifactSha256:
c8c152a29f83faee4e5333a99c0998ab2dfd4a9addc7aaf616dca5e6e0cddcc4
```

If the Stage-4 input or derived JSONL changes, summary validation fails.

## 11. Final MFE/MAE parity

Stage-5 running extrema were compared to both existing ParmTrade excursion implementations.

### `main.directional_excursion_pct`

```text
Stage5 MFE =  7.000000000000006
Legacy MFE =  7.000000000000001
Stage5 MAE = -10.999999999999998
Legacy MAE = -11.0
peak       = 107.0
trough     = 89.0
```

PASS within normal floating-point representation.

### `mfe_path.calculate_excursion_path`

```text
Stage5 MFE =  3.200000000000003
Legacy MFE =  3.200000000000003
Stage5 MAE = -2.400000000000002
Legacy MAE = -2.4000000000000057
peak       = 103.2 == 103.2
trough     = 97.6 == 97.6
status     = EVALUATED
```

PASS with existing numerical tolerance.

No existing MFE/MAE production function was modified.

## 12. Frozen Stage-5 fixture

Folder:

```text
fixtures/post_entry_stage5_derived_v1/
```

The Stage-4 input files are not copied. Metadata binds to them by SHA.

Frozen result:

```text
lifecycleCount              = 1
derivedRowCount              = 17
completeRunningStateCount    = 17
delta15m available           = 16
delta30m available           = 15
delta60m available           = 13
marketPhase replay           = 16 complete / 1 partial
final running MFE            = +0.20000000000000018%
final running MAE            = -0.30000000000000027%
final peak                   = 100.2
final trough                 = 99.7
final temporal marketPhase   = IGNITION
```

Frozen validation performs:

- Stage-4 input revalidation and feature↔raw reconciliation,
- every derived-row validation,
- lifecycle sequence validation,
- current-builder exact payload comparison to frozen derived rows,
- input/derived SHA binding validation,
- exact pathSnapshotId order parity with Stage 4.

## 13. Zero API evidence

The offline derived pass test patches the existing market acquisition functions to raise immediately:

```text
main.get_futures_klines
main.get_open_interest_history
main.get_historical_funding_rate
main.spot_confirmation
```

Stage-5 still builds all 17 rows successfully.

Result:

```text
Stage-5 market API call count = 0
```

The Stage-5 core package also contains no direct `requests`, `api_quota` or market acquisition imports.

## 14. Regression/freeze results

```text
Stage 5 targeted:          68 / 68 PASS
Stage 0–5 targeted:       291 / 291 PASS
Full unittest discovery: 862 / 862 PASS
python -m pytest:         908 PASS + 441 subtests PASS
Python compile:            87 / 87 PASS
```

Stage-0 semantic hash remains:

```text
dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d
```

Frozen Stage-1/2/3 and Stage-4 input SHA values are unchanged.

`main.py`, `feature_snapshot.py`, Stage-4 collector/eligibility/MarketStructure projection and Stage-4 frozen feature/raw artifacts are byte-identical to the approved Stage-4 v1.4 package.

## 15. Runtime behavior changed?

```text
Legacy scanner/trading behavior changed? NO
Stage-4 artifact changed?              NO
Stage-5 market API calls added?        NO
Stage-5 normal scan-loop integration?  NO
New future labels?                     NO
New TP/SL/exit/short policy?           NO
```

Stage 5 is a separate offline research-derived layer only.

## 16. Known limitations / deferred work

1. Final MFE/MAE parity on the frozen Stage-4 synthetic example is not a legacy-excursion comparison because that fixture does not contain a corresponding legacy excursion record; dedicated deterministic tests provide parity against both existing engines.
2. Missing Stage-4 scheduled rows remain best-effort derivable from observed bars, but running-state causal completeness becomes permanently PARTIAL after a missing post-entry bar; exact-window deltas remain unavailable and no hidden interpolation occurs.
3. MarketPhase replay requires a real T0 legacy anchor for exact initialization; missing T0 stays null/PARTIAL, and any later scheduled gap permanently marks MarketPhase history as PARTIAL even while best-effort replay continues.
4. Future remaining MFE/MAE, future giveback, peak proximity, reversal-short outcomes and LONG-exit/flip labels remain Stage 6.
5. Dynamic TP/SL/trailing/policy simulation remains Stage 7.

## Completion statement

Post-Entry Stage 5 has been implemented as a causal, future-label-free, zero-API derived-history layer over the immutable Stage-4 feature path. Running MFE/MAE preserves existing entry-anchor/excursion semantics, deltas use exact historical timestamps without forward-fill, MarketPhase is replayed through the existing production state machine, and derived outputs are deterministic and cryptographically bound to their Stage-4 source artifacts.

## Clean-staging verification

A clean tree was rebuilt from the approved Stage-4 v1.4 ZIP and only the approved Stage-5 files plus the two stage-progression scope-test updates were overlaid. In that clean tree:

```text
Stage 5 targeted:          68 / 68 PASS
Stage 0–5 targeted:       291 / 291 PASS
Full unittest discovery: 862 / 862 PASS
python -m pytest:         908 PASS + 441 subtests PASS
Python compile:            87 / 87 PASS
```

The final delivery ZIP is generated from this clean file set after cache/test-output removal and a fresh SHA256 manifest.

## Final clean file-set / manifest

Relative to the approved Stage-4 v1.4 package:

```text
existing files changed: 2   (stage-progression scope tests only)
new Stage-5 files:      23  (includes Stage-5 hardening test)
files removed:           0
SHA256SUMS entries:    495
SHA256SUMS check:      495 / 495 PASS
```

No Stage-0–4 runtime implementation file is changed by Stage 5.

---

# Stage 5A Hardening Addendum

## Why this hardening was required

The initial Stage-5 implementation correctly computed running MFE/MAE, giveback and exact-time deltas, but a missing scheduled Stage-4 snapshot could make the best-effort running extrema incomplete while later rows returned to `COMPLETE`. MarketPhase replay had the same causal-confidence issue after missing history, and T0 absence could incorrectly fall back to a fabricated initialization path.

Stage 5A fixes confidence semantics without changing the approved excursion mathematics.

## Causal completeness

`runningState` now persists:

```text
runningStateHistoryComplete: bool
```

It starts true at the entry anchor. Missing a required post-entry scheduled bar or missing post-entry high/low turns it false, and sequence validation forbids any later false→true recovery. Rows after the gap remain:

```text
derivedQuality.runningState = PARTIAL
missingDerivedFeatures += RUNNING_STATE_HISTORY_INCOMPLETE
```

The stored MFE/MAE values remain the extrema of actually observed bars; they are explicitly not claimed to be exact after a gap.

`temporalMarketPhase` now persists:

```text
marketPhaseHistoryComplete: bool
```

T0 initialization is accepted only from an actual T0 `TIMELINE_REUSE` row with a valid legacy phase. Missing T0 produces null phase/candidate/confirmation state with `MISSING_T0_MARKET_PHASE_STATE`. A middle scheduled gap permits best-effort state-machine replay, but quality remains `PARTIAL` with `MARKET_PHASE_HISTORY_GAP` through the rest of the lifecycle.

## Transition semantics

Active S/R zone IDs now come from:

```text
supportResistance.supports ∪ supportResistance.resistances
```

rather than all reconstructed `zones`. A broken zone therefore leaves the active set and can correctly appear in `rawSetDiff.*.zones.removed`.

## Durable contract hardening

Persisted records now re-derive and exact-compare:

- `derivedQuality`,
- overall `dataQuality`,
- `missingDerivedFeatures`.

The future-label guard is prefix-aware and rejects Stage-6 families such as `finalPeak*`, `shortMfe*`, `shortMae*`, `longExitLabel*`, `flipLabel*`, `shortOpportunity*`, and `flipOpportunity*`; `futures*` remains allowed.

MarketPhase values are enum-validated against:

```text
IGNITION
EXPANSION
ACCEPTANCE
DECAY
EXHAUSTION
FAILED
```

Unavailable transition records must have null transition payloads and unavailable raw-set-diff payloads.

## MFE/MAE math unchanged

A 1,000-path randomized comparison against `main.directional_excursion_pct()` after this hardening produced:

```text
MFE mismatches = 0
MAE mismatches = 0
```

No Stage-0/1/2/3/4 production/runtime source was modified by this hardening.


---

# Stage 5B — Persisted MarketPhase & Transition Type Contract Hardening

This narrow hardening changes validation only; Stage-5 builder output, schema/engine versions, frozen fixture bytes, running MFE/MAE mathematics, deltas, MarketPhase replay and all Stage-0–4 runtime behavior remain unchanged.

## COMPLETE MarketPhase invariant

A persisted `temporalMarketPhase` with `quality=COMPLETE` must also have:

```text
marketPhaseHistoryComplete = true
phase                     = valid production phase
candidate                 = valid production phase candidate
confirmationCount         = int >= 0
```

The missing-T0 / causal-gap PARTIAL contract continues to allow null phase/candidate/confirmation state where semantically required.

## Typed transition endpoints

Persisted transition `from` / `to` endpoints are now domain-typed:

- `trend`, `setupType`, `opportunityType`, MarketStructure `quality`, nearest zone state: `str | null`;
- `insideSupport`, `insideResistance`, `insideBullishFvg`, `insideBearishFvg`: `bool | null`.

Mappings/lists cannot be hidden inside transition endpoints, closing a path where future/result payloads such as `tpSlOutcome` or `mfePct` could otherwise be embedded under a valid transition key.

## Direct mutation evidence

The following persisted mutations are rejected:

```text
COMPLETE phase = null
COMPLETE candidate = null
COMPLETE confirmationCount = null
trend.from = {tpSlOutcome: TP}
trend.from = {mfePct: 99}
trend.from = [future, payload]
insideResistance.from = "false"
```

Frozen Stage-5 derived path SHA remains `c8c152a29f83faee4e5333a99c0998ab2dfd4a9addc7aaf616dca5e6e0cddcc4`.


---

# Stage 5C — MarketPhase Version Metadata Contract Hardening

This final narrow persisted-contract hardening changes validation only. A `temporalMarketPhase` record now enforces:

```text
marketPhaseVersion != null
→ non-empty, non-whitespace str

quality = COMPLETE
→ marketPhaseVersion required
```

Direct mutations `None`, `""`, and whitespace-only versions on a COMPLETE row are rejected. PARTIAL missing-T0/history-gap semantics remain valid. The frozen Stage-5 derived path SHA remains `c8c152a29f83faee4e5333a99c0998ab2dfd4a9addc7aaf616dca5e6e0cddcc4`.
