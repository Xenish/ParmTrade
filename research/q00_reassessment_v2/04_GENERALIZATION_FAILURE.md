# R04 · July 25–28 changes several answers, but cannot explain every failure

Unless identified as a historical result, columns use chronological J23/J25/A14. Each period is consumed. The two adjacent July blocks share a scan timestamp. Held-out in a fold means excluded from that model fit.

|Event-weighted scanner median, except last three rows|J23|J25|A14|
|---|---:|---:|---:|
|Prior 1h gain (%)|3.88|3.52|3.91|
|Hourly ATR (%)|2.85|2.58|2.71|
|24h quote turnover (million)|22.2|26.4|18.2|
|RVOL / taker-buy share 1h (%)|2.72 / 53.38|2.79 / 53.62|2.73 / 53.49|
|1h OI growth (%) / funding rate (%)|0.51 / 0.005|0.73 / 0.005|0.42 / 0.005|
|BTC 1h return (%) / advancing symbols 15m (%)|−0.002 / 51.23|+0.087 / 51.42|+0.026 / 45.92|
|Mean future MFE / signed MAE, PASS (bps)|527 / −526|733 / −523|526 / −509|
|Fixed LONG / unconditional FRONT_RUN (bps, respectively per PASS / per FR)|−31.55 / +6.25|+13.14 / −5.09|−12.39 / +36.38|
|Admitted FR later confirmed|34/40|30/42|64/72|

J25 contains more upside extension, a lower FR confirmation rate, and a reversal of which fixed direction paid on average. Differences in median contemporaneous taker share or funding are much smaller. A higher average future MFE despite a lower median contemporaneous ATR is a warning against naming the cause from aggregate descriptors alone.

### Attribution checks and ranking

|Rank / explanation|For|Against, uncertainty and discriminating evidence|
|---|---|---|
|1. Labels describe range or morphology better than signed action value|Movement separates excursion; protected recovery and FR survival rank morphological targets. Signed HOLD and directions have weak or nonmonotonic transport. Even mirrored directions preserve large ceilings.|Some direct objectives were already tested and failed. A precommitted signed target tested prospectively across independent calendar blocks would distinguish objective choice from weak signal.|
|2. Finite market periods, correlated paths and changing payoff composition|690 episodes but eight scan days. J25 flips fixed LONG/SHORT means. Ranks have wide symbol intervals; repeated symbols and overlapping horizons are measurable. Three period estimates do not separate drift from sample noise.|Historically several distinct families reverse in the same block; a shared state remains plausible. Need new blocks across a longer calendar and uncertainty over blocks themselves.|
|3. Changing conditional mapping, plausibly market participation or unobserved liquidity|Positive BTC/turnover/OI context and large future upside in J25 coincide with lower value of early shorts. The reported direction FLOW and LONG Recovery frontiers reverse there.|New signed HOLD sequence performs best in J25. Historical SHORT path regret worsens in **all three** holdouts. Same-tick sign agreement is 54.9% over 237 distinct-symbol pairs versus 52.2% under independent signs with pooled prevalence; pair reuse and changing time composition preclude an independent significance test. Need synchronous market controls and matched observations of flow/liquidity.|
|4. Entry maturity and symbol mix|Candidates enter after a rise; event populations and available spot coverage differ across symbols. A first-per-symbol restriction changes pooled fixed LONG to +8.86 bps.|Standardizing all blocks to J25's four prior-1h-return bin frequencies leaves LONG at −31.29/+13.14/−12.71. Equal-weighting the same 20 PASS symbols in all three gives −38.24/+43.37/−15.19. Neither simple explanation removes the reversal. These are diagnostic reweightings on consumed data. Need within-name, matched market-state repetitions.|
|5. Simulation or temporal contamination|Candle resolution affects 24 PASS ordering labels; July dataset IDs collide and one snapshot is shared. A forced single-capital slot changes the estimate. Unrealized execution costs matter.|Correct run-keyed 5m values reproduce, and switching to the next open barely changes the base. There is no demonstrated leakage in the audited predictors. Missing source lineage in an old report is not evidence of a specific leak. Verify on timestamped quotes and original calculation traces.|

**Historical failure pattern.** The Q07 90/10 staging gain fell to roughly two tenths of a basis point in its July validation. Q08's evolving ordering was largely explained by current-return/proximity. Q09's danger monitoring also captured winners that recovered, and its escalation harmed July. LONG signed V5/V15/V30 had negative correlations in J25 across all three horizons, near zero elsewhere. In the direction report the FLOW economic Q5–Q1 frontier changed versus baseline by +214/−100/+73 bps; STRUCTURE by +164/−62/+78. The SHORT realization path worsened OOP within-time rho by −0.013/−0.046/−0.032. Q10's highest-survival quintile had earlier-entry value versus waiting of +81/−150/−93 bps/trade. Exact Tail 0.25x sizing missed its opportunity-retention gate in both July blocks. Each is a different denominator and objective. Full sources are identified in the claims registry.

**Validation design.** One row per lifecycle. LOPO may use later calendar blocks for training and is retrospective. Forward-only folds train J23→J25 and both July→A14. Use the group's first decision and last conservative label time; discard training intervals overlapping the holdout and an additional four-hour embargo on either side. LOPO train sizes are 403/379/240; forward train sizes 95/240. Fit imputation, scale, intercept and coefficients in training only. No threshold search. Row weights are per lifecycle in our comparisons; the historical LOPO closure reports used their own symbol-balanced fits. Differences between validation methods are retained in fold_predictions.csv.

**Calibration and noise.** Static T+15 HOLD prediction minus realized signed value averaged −64/−110/+88 bps by holdout. The corresponding remaining-MFE errors were +2/−130/+43. Both rank and calibration require evaluation. A bias difference can reflect a shifted marginal outcome distribution, a conditional shift, or sample variation. Slow changes in calibration cannot be identified from these few discontinuous blocks. Symbol bootstrap and UTC four-hour cluster bootstrap are separate sensitivity analyses; neither models joint long-run period uncertainty. First-symbol and common-symbol restrictions address distinct concentration questions.

**Verdict.** A recurring substitution of an easier target for a harder decision is supported, and period composition contributes materially to uncertainty. Conditional regime change is plausible, its cause is unidentified, and J25 is not a universal failure regime.
