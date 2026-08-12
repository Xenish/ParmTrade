# IMPLEMENTATION REPORT — ParmTrade Post-Entry Stage 7

## Status

Stage 7 Policy Simulator + TP/SL Integration + Stage 7A durable binding hardening: **PASS (assistant verification)**.

Stage7 creates an offline causal execution laboratory above frozen Stage4/5 sources. Stage6 future labels are physically separated into an evaluation-only phase. No production scanner/execution behavior is changed.

## Architecture delivered

```text
Stage4 current-time feature path  ─┐
Stage5 causal derived path       ─┴─> Stage7 SIMULATION (no Stage6 import/load)
                                      ├─ post_entry_policy_events.jsonl
                                      ├─ post_entry_policy_simulations.jsonl
                                      └─ post_entry_policy_summary.json

Stage6 future labels + completed simulation
                                      ↓
                                  Stage7 EVALUATION
                                      └─ post_entry_policy_evaluations.jsonl
```

### New package

- `post_entry_research/policy_simulator/config.py`
- `post_entry_research/policy_simulator/models.py`
- `post_entry_research/policy_simulator/policies.py`
- `post_entry_research/policy_simulator/registry.py`
- `post_entry_research/policy_simulator/execution.py`
- `post_entry_research/policy_simulator/artifacts.py`
- `post_entry_research/policy_simulator/batch.py`
- `post_entry_research/policy_simulator/evaluation.py`
- `post_entry_stage7.py` explicit offline CLI

### Policies

- `NO_OP_V1`
- `FIXED_TPSL_PARITY_V1` adapter to existing `tp_sl.py`
- `ScriptedPolicy` execution-semantic test helper

No dynamic profit-protection policy, momentum-decay exit policy, structure-break policy, reversal-short decision rule, ranking, grid search, training, or production decision rule is introduced.

## Causal execution contract

Generic decision at snapshot T is observed only after the closed T source bar is known. Market-size action executes at the next 15m bar OPEN. Resting order update becomes active at that same next OPEN, then gap marketability and intrabar high/low are evaluated. T+240 policy decision is suppressed and an open position is force-closed at the final Stage4 `analysisPrice`.

T0 signal candle is not replayed as post-entry execution data.

### Generic gap rule

`NEXT_BAR_OPEN_V1`: a LONG protective stop/TP already marketable at next open fills at that open, not at a better historical order level. SHORT is symmetric.

### Legacy Fixed TP/SL rule

`FIXED_TPSL_LEGACY`: existing `tp_sl.py` level/ambiguity/gap semantics are preserved for benchmark parity. This adapter does not use the generic gap rule.

## Partial and SHORT support

LONG partial close accounting is fully implemented. Realized return contribution uses initial-position fraction. Frozen regression covers a 50% partial followed by later close.

Preferred Stage7 architecture support is implemented for scripted SHORT execution only:

```text
LONG_OPEN → FLAT → SHORT_OPEN → FLAT
```

There is no automatic LONG→SHORT flip. Same-decision `EXIT_LONG + ENTER_SHORT` is rejected. No real short policy is included.

## Leakage protection

`PolicyObservation` is an immutable/defensive Stage4+5 projection. It has no Stage6 field. Recursive leakage scan rejects future/result label families while preserving causal `running*`, giveback and legitimate Binance `futures*` names.

Simulation modules do not import Stage6. `evaluation.py` is the only Stage7 module allowed to import/load future labels. Simulation succeeds with Stage6 files absent; evaluation requires them.

Durable `POLICY_DECISION` metadata is also future-key scanned so persisted event corruption cannot inject Stage6 targets into the policy audit trail.

## Source isolation / API isolation

Stage7 binds to the frozen source schedule 15m/240m, requires a complete 17-row Stage4 lifecycle and exact Stage4↔Stage5 identities, and makes zero market API calls.

Stage4/5 SHA are checked before/after simulation. Stage6 and simulation SHA are checked before/after evaluation.

## Durable integrity

Persisted loaders reconstruct and verify:

- event deterministic IDs/order
- decision exact schema/actions
- decision→order update exact price/fraction binding
- market/partial/SHORT entry next-bar-open fills
- generic gap open fills
- intrabar TP/SL source-bar crossing
- same-bar ambiguity configured-policy selection
- event-derived gross return
- leg summary side/chronology/gross/final exit
- track-end close price/time
- simulation Stage4/5 SHA binding
- simulation summary canonical reconstruction
- evaluation canonical reconstruction from simulation + Stage6

Fixed TP/SL scenario unknown keys are rejected. Caller-owned scenario dictionaries are defensively copied into an immutable mapping so later external mutation cannot change config hash or levels. Silent policy-config field acceptance is not allowed.


## Stage 7A durable source-binding hardening

Stage7A tightens only persisted simulation/event validation. It rejects orphan events, recomputes deterministic simulation/decision identities, binds simulation entry identity to Stage4 T0, binds each simulation execution config to the current loader config, enforces execution-event/source-decision timestamps, validates exact initial/close state contracts, and applies future/result leakage guards to metadata for every event type.

The `futureShort*` vs legitimate Binance `futures*` distinction is token-aware. Frozen Stage7 event/simulation/evaluation bytes are unchanged.

Mutation matrix: **16/16 PASS**.

## Frozen Stage7 fixture

Directory: `fixtures/post_entry_stage7_policy_simulator_v1/`

Policies/simulations: 5
Events: 68
Evaluations: 5

- `NO_OP_V1`: track-end force close
- `FIXED_TPSL_PARITY_V1`: legacy time-stop on frozen flat source
- `SCRIPTED_EXIT_T30`: T30 decision, next-bar-open exit
- `SCRIPTED_PARTIAL_T30_EXIT_T60`: 50% partial + later remaining exit
- `SCRIPTED_LONG_EXIT_SHORT_ENTRY`: LONG close → neutral FLAT observation → scripted SHORT entry/exit

Frozen SHA:

```text
events      dc70c3a0d90ef770f3f80b0f6bdbbfe261ab930bf5ad9822d6f50fa6f09625a8
simulations 903becf625686a2f7867b2ef467fa3cadf0ed1caa5706455dea0ece83a238407
evaluations a258ef73f7127442a365d3f2c867198126a4ac43f2b63b7d47cbc9be04058dad
summary     0e9b4eed6b5c30b5953d56398f94e373d24f5cd61c6fcce0385ba27123ac18c3
metadata    704ad51de5df11f9d6412412aa32f1cb6ff4a49935f9f59c5d4a5b9be44bf155
```

Source SHA bindings:

```text
Stage4 feature 7e1ba8336d1ae0a8d104322998ad7f8250527b38e16341147f89a3f8932dad1c
Stage5 derived c8c152a29f83faee4e5333a99c0998ab2dfd4a9addc7aaf616dca5e6e0cddcc4
Stage6 labels  060e0ca7a0c26f171a85c71deb7931f993c914e25a9310372b12c8f7184d971d
```

## Upstream regression freeze

Byte-identical versus Stage6A baseline:

- `main.py`
- `feature_snapshot.py`
- `tp_sl.py`
- `mfe_path.py`
- `candidate_variants.py`
- Stage3 tracker/scheduler
- Stage4 collector/acquisition/artifacts
- Stage5 derived/running/deltas/transitions/phase adapter
- Stage6 future labels/config/artifacts/label math

Stage0 semantic hash remains:
`dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d`

Frozen fixture SHA remain:

```text
Stage1 08116b88f129fd27df70062a03c184f6354359d42e26622206d514a007e1a07a
Stage2 fa26dae347e1bb4dd0126f8e4b8aebfce2e618cd0b47b017d661375acd50ea9c
Stage3 8cecaca1d7d2becabb7859b2ddef4ea5067d84542306773b07cd09cdbe0126e8
Stage4 7e1ba8336d1ae0a8d104322998ad7f8250527b38e16341147f89a3f8932dad1c
Stage5 c8c152a29f83faee4e5333a99c0998ab2dfd4a9addc7aaf616dca5e6e0cddcc4
Stage6 060e0ca7a0c26f171a85c71deb7931f993c914e25a9310372b12c8f7184d971d
```

## Final clean-package verification

- Stage7 targeted: 124/124 PASS (108 Stage7 + 16 Stage7A)
- Upstream Stage0–6 targeted: 403/403 PASS
- Combined targeted matrix: 527/527 PASS
- Upstream full unittest: 974/974 PASS
- Stage7 unittest: 108/108 PASS
- Full unittest root module matrix: 1098/1098 PASS (executed as clean upstream + Stage7 groups because historical-run allocation tests intentionally create working-tree run directories)
- Standalone MarketStructure unittest: 46/46 PASS
- Total unittest coverage including standalone MarketStructure: 1144/1144 PASS
- Upstream pytest: 1020 passed + 542 subtests
- Stage7 pytest: 124 passed + 3 subtests
- Full pytest matrix: 1144 passed + 545 subtests
- Python compile: 120/120 PASS

Final manifest-driven pre-delivery package was extracted independently and is rebuilt below from a clean manifest after Stage7A; final-package counts are recorded in TEST_REPORT_POST_ENTRY_STAGE_7.txt. Test-generated `historical_runs/*__run-*`, `__pycache__`, `.pytest_cache` and `.pyc` files are excluded from the delivery tree. The final ZIP is rebuilt after this report update with no source-code changes.

## Known limitations

1. Fixed TP/SL `EXCLUDE` same-bar ambiguity is fail-fast instead of producing a completed numeric-PnL simulation record; conservative/optimistic parity is frozen.
2. SHORT support is scripted execution infrastructure only; no reversal-short research rule is supplied.
3. LONG partial close supported; SHORT partial close is not.
4. LONG re-entry and SHORT→LONG transition are disabled.
5. No 1m intrabar replay.
6. Default cost model is zero; explicit fixed-bps is test/research-only.
7. No leverage/margin/liquidation or realized funding history.
8. Invalid policy action/exception is fail-fast in v1; no silent HOLD fallback.
9. Evaluation is decision-time Stage6 label context, not execution-open future-label reconstruction.
10. No policy ranking, optimization, train/test split or production policy is part of Stage7.
