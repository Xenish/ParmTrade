ParmTrade — AŞAMA 4 Fresh Structural Recovery V1 Reference

Files:
1) multi_horizon_lifecycle_rows.csv
   - Original historical research output.
   - Rows: 220
   - SHA256: 5d1c43ea832d4de86a512e3d2c0a177abfc70d888549832af92faf76ff71e150

2) fresh_sr_v1_blockA_golden_184.csv
   - Outcome-free golden reference restricted to frozen Prod4 PASS Block A lifecycle IDs.
   - Rows: 184
   - SHA256: 32cad90f398e44d3385e8aa3ad5a93dabc07e5c6a9e748cfab246aa8f7e35026

IMPORTANT CONTRACT
- Do NOT use MFE/MAE/TP/SL or any future/post-entry outcome to reconstruct searchFresh.
- Inputs must be pre-entry causal 15m candle history and signal-time metadata only.
- Golden outputs are searchFresh_* fields in fresh_sr_v1_blockA_golden_184.csv.
- Historical searchFresh implementation source code was not recovered from the available archive/library.
- Therefore reconstruct by behavioral parity against the golden fixture; do not change thresholds to improve results.
- Fresh geometry is evaluated only AFTER searchFresh outputs match:
    freshGeometry = searchFresh_pattern == true
                    AND searchFresh_age <= 120
                    AND searchFresh_recoveryPct <= 6.0
- Missing pivot must remain explicit data-quality/unavailable state; do not silently map missing to a normal non-fresh observation.
- Exit gate: 184/184 exact parity on searchFresh outputs (numeric values within deterministic floating tolerance only where necessary).

Known historical fields:
searchFresh_pattern
searchFresh_idx
searchFresh_age
searchFresh_low
searchFresh_priorlow
searchFresh_recoveryPct
searchFresh_depthAtr
searchFresh_recoveryFraction
searchFresh_prePeak

Optional diagnostic historical fields also retained:
searchPivot_pattern
searchPivot_idx
searchPivot_age
searchPivot_low
searchPivot_depthAtr
