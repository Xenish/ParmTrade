# CHANGELOG — Post-Entry Stage 7

## Stage 7 — Policy Simulator + TP/SL Integration

### Added
- `post_entry_research/policy_simulator/` offline simulation package.
- Strict immutable `PolicyObservation` (Stage4+5 only).
- `NO_OP_V1`, `FIXED_TPSL_PARITY_V1`, deterministic `ScriptedPolicy`.
- Generic next-bar-open market execution and resting-order replay.
- LONG partial close accounting.
- Scripted LONG→FLAT→SHORT execution support without automatic flip.
- ZeroCost and explicit FixedBps execution-cost models.
- Deterministic event/simulation/evaluation JSONL artifacts and canonical summary.
- Simulation/evaluation physical separation; Stage6 imported only by evaluation module.
- Source SHA/read-only binding and 15m/240m schedule binding.
- Durable event→decision→Stage4 source reconciliation.
- Existing `tp_sl.py` Fixed TP/SL adapter parity.
- Frozen Stage7 fixture with five policies.
- Explicit offline `post_entry_stage7.py` CLI.

### Integrity hardening
- Fixed TP/SL scenario unknown keys reject.
- Fixed TP/SL caller-owned scenario mapping is defensively copied/frozen; external mutation cannot drift policy hash/levels.
- Event decision actions rebuilt as canonical `PolicyAction`.
- Future/result keys cannot be injected into durable policy decision metadata.
- Non-triggered resting order event mutation is caught via decision binding.
- Same-bar TP/SL persisted event must obey configured ambiguity policy.
- Simulation leg summaries must equal event-derived gross and final exit.

### Unchanged
- Legacy scanner/main runtime.
- Stage4 collector/acquisition/artifacts.
- Stage5 derived/running/delta/market-phase math.
- Stage6 future-label math/artifacts.
- Existing `tp_sl.py`, `mfe_path.py`, `candidate_variants.py`, MarketStructure math.

### Explicitly not added
- Dynamic exit rule.
- Production/research reversal SHORT decision policy.
- Hyperparameter search / policy ranking.
- Leverage/margin/liquidation.
- Fabricated fees/slippage/funding.
- 1m execution replay.

## Stage 7A — Durable Simulation/Event Source-Binding & Leakage Hardening

### Added / hardened
- Orphan event rejection: durable event `simulationId` set must exactly equal durable simulation set.
- Deterministic `simulationId` is recomputed from lifecycle + policyConfigHash + executionConfigHash.
- Persisted simulation identity is exact-bound to Stage-4 T0 (`lifecycleId`, symbol, direction, entry time/price).
- Per-simulation execution config/hash must exactly equal the loader/current batch execution config.
- `POLICY_DECISION` metadata is canonically reconstructed; deterministic decisionId, reasonCodes, policyMetadata and actions are exact-validated.
- Execution event `eventTimeMs == executionTimeMs`; policy-origin events are bound to the matching source decision time/path.
- Initial lifecycle `POSITION_OPENED` full state/fraction/reason/metadata contract is exact.
- All event metadata is recursively future/result leakage-scanned; legitimate `futures*` remains allowed while `futureShort*` is rejected token-safely.
- `POSITION_CLOSED` is exact-bound to the immediately preceding full-close fill.
- Unknown/unconsumed durable event semantics fail hard.
- Policy summary validates every simulation executionConfigHash/config against the current batch config.

### Regression
- 16/16 Stage7A mutation tests PASS.
- Frozen Stage7 events/simulations/evaluations bytes unchanged.
- Stage6A source-schedule/summary/threshold hardening and Stage5 marketPhaseVersion contract remain PASS.
