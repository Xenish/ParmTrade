# ParmTrade MFE Stage 3 — Plan Compliance Report

## Overall result

PASS — the Stage 3 implementation satisfies the supplied MFE Path Analytics specification without changing scanner decision logic.

## Plan test matrix

1. Earliest maximum MFE selected — PASS
2. Earliest MAE selected — PASS
3. LONG high/low semantics — PASS
4. SHORT inverse high/low semantics — PASS
5. timeToMfe minutes — PASS
6. timeToMae minutes — PASS
7. Exact +1% milestone hit — PASS
8. +0.999% does not hit +1% — PASS
9. Same candle can hit +1/+2/+3 — PASS
10. Same-candle milestone times may be equal — PASS
11. Unhit milestone remains null — PASS
12. SHORT milestone semantics — PASS
13. Same-candle MFE/MAE order null — PASS
14. Different-candle MFE/MAE order — PASS
15. Intrabar order is not invented — PASS
16. Post-MFE worst price — PASS
17. Percentage-point giveback — PASS
18. Relative giveback — PASS
19. MFE in final candle policy — PASS
20. End retention — PASS
21. Negative end return / negative retention — PASS
22. preMfeMae uses only candles through MFE — PASS
23. preMfeMae when MFE is first candle — PASS
24. Milestone continuation denominator — PASS
25. Transition time only for records hitting both milestones — PASS
26. Time bucket boundaries deterministic — PASS
27. Variant universes stay separated — PASS
28. OI subgroup assignment — PASS
29. Missing candle -> PARTIAL — PASS
30. PARTIAL excluded from COMPLETE aggregate — PASS
31. Outcome-only computation does not mutate candidate lifecycle — PASS
32. Existing MFE/MAE equals path-engine MFE/MAE — PASS
33. Candidate source artifacts remain unchanged — PASS
34. Variant lifecycle remains unchanged — PASS
35. All existing tests pass — PASS

## Acceptance criteria

1. Every completed candidate path carries timeToMFE — PASS
2. Every completed candidate path carries timeToMAE — PASS
3. +1/+2/+3/+5 milestone times available — PASS
4. Post-MFE giveback calculated — PASS
5. pre-MFE MAE calculated — PASS
6. 15m intrabar uncertainty explicit — PASS
7. Milestone continuation matrix generated — PASS
8. Per-variant path comparison generated — PASS
9. Path MFE/MAE compatible with existing excursion MFE/MAE — PASS
10. Scanner decision mechanism unchanged — PASS
11. Entire test suite passes — PASS

## Integration checks

- FULL_RUN automatically writes `mfe_path/` — PASS
- EVALUATION_ONLY with candidate artifacts writes evaluated `mfe_path/` — PASS
- EVALUATION_ONLY without candidate artifacts keeps old behavior — PASS
- shared evaluation candle cache prevents an additional path fetch in the cache-reuse fixture — PASS
- source SCAN_ONLY candidate artifacts stay immutable — PASS
- candidate-specific signalPrice is used — PASS

## Out-of-scope safeguards

No implementation was added for:

- dynamic TP,
- trailing stop,
- MFE-percent exit optimization,
- milestone-speed production exits,
- 1m intrabar resolution,
- position sizing,
- real-order simulation.

## Threshold regression

Current scanner constants remain:

- min 1h price change: 1.0%
- max 1h price change: 10.0%
- min 15m RVOL: 1.5
- min normalized move: 1.0 ATR

No candidate threshold was changed by Stage 3.
