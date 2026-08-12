# Post-Entry Research Stage 0–9 Architecture

```text
Stage 0–3  baseline, contracts, lifecycle tracking
Stage 4    current-time feature path
Stage 5    causal running state and temporal deltas
Stage 6    future research labels
Stage 7B   causal policy simulation + canonical durable-summary replay
Stage 8    offline, leakage-safe analysis laboratory
Stage 9    release audit and infrastructure freeze
```

Stage 6 is permitted only for Stage 7 evaluation, Stage 8 labels and Stage 9 audits. It is not an input to the scanner, Stage 4/5, or Stage 7 policy decision/execution paths.

Stage 8 source knowledge is an append-only canonical SHA registry, not caller-controlled metadata. Knowledge status is assigned per source run. Confirmatory runs bind source/config/split, record configured CI level and observed/expected direction, and holdout requires a `PASS` validation plus a persisted access ledger.

Stage 9 has two distinct gates: frozen-artifact compatibility for Stage 0–3 evidence and a real offline synthetic producer rebuild for Stage 4–8. Release PASS is derived from these gates, active targeted tests, dynamic leakage canaries, exact-whitelist packaging and clean-room evidence; the lock is written last.
