# ParmTrade — Post-Entry Stage 7A
# Durable Simulation/Event Source-Binding & Leakage Hardening

Stage 7A changes only durable validation. Causal execution math, next-bar-open timing, TP/SL parity, partial accounting, scripted SHORT state machine and Stage6 evaluation separation are unchanged.

## Durable invariants

- `set(event.simulationId) == set(simulation.simulationId)`; orphan or eventsiz simulations fail.
- `simulationId = deterministic_simulation_id(lifecycleId, policyConfigHash, executionConfigHash)`.
- Simulation lifecycle identity/entry anchor exactly matches Stage4 T0.
- Persisted `executionConfig` and hash exactly match the loader's current config.
- `POLICY_DECISION` is canonical: deterministic `decisionId`, exact source time/path, typed reasonCodes/policyMetadata/actions.
- All execution events have `eventTimeMs == executionTimeMs`.
- Queued-policy events bind `decisionObservedAtMs` to their exact `POLICY_DECISION` source snapshot.
- Initial LONG `POSITION_OPENED` is exactly `FLAT -> LONG_OPEN`, fraction 1.0, reason `LIFECYCLE_ENTRY`, metadata `{}`.
- Event metadata for every type is future-label-free and event-specific exact shape is enforced.
- A `POSITION_CLOSED` row must exactly mirror the immediately preceding full-close fill's time/path/side/price/reason and end FLAT with zero remaining fraction.
- Unknown event semantics fail rather than being silently ignored.

## Leakage distinction

Token-aware leakage checking allows genuine Binance keys such as `futuresRvol`, but rejects research target families such as `futureShortMfe60m` in every causal event metadata payload.

## Frozen-output rule

This hardening must not rewrite valid Stage7 artifacts. Frozen Stage4, Stage5, Stage6 and Stage7 event/simulation/evaluation bytes remain unchanged; only validators/tests/docs/manifest change.
