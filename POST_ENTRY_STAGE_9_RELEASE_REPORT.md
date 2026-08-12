# Post-Entry Stage 9 Release Report

The Stage-9 runner executes an offline real-producer acceptance chain for Stage 4–8:

`FrozenMarketDataProvider -> Stage4 collector -> Stage5 derived builder -> Stage6 label builder -> Stage7 simulator/evaluator -> Stage8 analysis`.

The acceptance population contains at least 30 lifecycles and the Stage8 result must be `COMPLETE`. Determinism rebuilds this real producer chain independently as A/B and compares Stage4–8 core artifact bytes. Stage 0–3 are not claimed as live producers in this chain; their release coverage is frozen, hashed compatibility/report evidence.

Release status is evidence-derived. Stage8 final, Stage9 final and critical Stage7B smoke suites are actively executed. Stage 4–8 additionally receive the real-producer E2E rebuild above; Stage 0–3 are represented by hashed frozen PASS evidence. Static leakage inspection is supplemented by dynamic Stage6-mutation and Stage6-missing canaries.

The project package is created only from the exact `SHA256SUMS.txt` whitelist. Clean-room acceptance requires the actual package file set to equal that whitelist before compile/import/SHA checks. Generated `historical_runs/*__run-*` artifacts are therefore excluded.

Final order is audits and tests, package, clean-room, final manifest, then immutable release lock. The final manifest hashes test, determinism, security, clean-room, cross-artifact and producer-acceptance evidence.

Release type is `INFRASTRUCTURE_FREEZE`; no production decision behavior is changed. See the manifest for the exact artifact hashes and audit results.
