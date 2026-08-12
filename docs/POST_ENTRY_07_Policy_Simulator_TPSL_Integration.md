# ParmTrade — Post-Entry Stage 7
# Policy Simulator + TP/SL Integration

## Amaç

Stage 7, Stage 4 current-time feature path ve Stage 5 causal derived path üzerinde çalışan, production'dan izole, deterministic ve zero-API bir policy execution replay katmanıdır. Stage 6 future labels policy kararına verilmez; yalnız ayrı evaluation fazında okunur.

```text
Stage 4  current-time truth
Stage 5  causal history state
        ↓
Stage 7A simulation (Stage 6 YOK)
        ↓
policy events + simulations

Stage 6 future labels
        +
completed simulations
        ↓
Stage 7B evaluation
        ↓
policy evaluations
```

## Fiziksel ayrım

Simulation artifact'leri:

- `post_entry_policy_events.jsonl`
- `post_entry_policy_simulations.jsonl`
- `post_entry_policy_summary.json`

Evaluation artifact'i:

- `post_entry_policy_evaluations.jsonl`

Simulation record Stage-6 SHA taşımaz. Evaluation record `simulationArtifactSha256` ve `inputFutureLabelArtifactSha256` ile bağlanır.

## Dependency / leakage contract

`post_entry_research.policy_simulator.evaluation` dışında policy-simulator runtime modülleri Stage-6 future-label modüllerini import etmez. Stage0–6 runtime modülleri Stage7'yi import etmez.

`PolicyObservation` yalnız Stage4+Stage5 projection'ıdır ve defensive immutable copy taşır. Recursive future/result leakage guard şu aileleri policy observation/decision durable payload'ında reddeder: `future*`, `remaining*`, final-peak/result-label aileleri, short-MFE/MAE label aileleri. `runningMfe`, `runningMae`, `runningPeak`, `giveback` ve meşru `futures*` alanları current/causal olduğu için serbesttir.

## Source contract

Stage7 v1 yalnız frozen post-entry source schedule'ını destekler:

```text
interval = 15m
tracked horizon = 240m
expected snapshots = 17
```

Eksik/duplicate/farklı schedule source `UNSIMULATABLE_SOURCE_PATH` ile reddedilir. Stage4/5 artifact'leri simulation öncesi/sonrası SHA ile read-only doğrulanır. Evaluation aynı şekilde simulation ve Stage6 source artifact'lerini mutate edemez.

## Causal execution timeline

Her T snapshot için policy kararı kapanmış bar sonrasında gözlenir. Generic market action T'de verildiğinde bir sonraki post-entry bar open'ında execute edilir. Stage4'te bu open, bir sonraki snapshot'ın `latestClosed15mBar.open` alanıdır.

```text
1. previous decision market-size action → current bar OPEN
2. previous decision resting-order update → current bar OPEN itibarıyla active
3. active position/order → current bar OPEN gap check
4. current bar HIGH/LOW intrabar trigger check
5. bar CLOSE
6. current Stage4+5 PolicyObservation → policy.decide()
7. action next bar için queue
```

T+240'da policy kararı çağrılmaz. Açık position final `analysisPrice` ile `TRACK_END_FORCE_CLOSE` (Fixed TP/SL legacy adapter için legacy max-hold reason) üzerinden kapatılır. T0 signal candle execution/high-low replay'e dahil edilmez.

## Generic dynamic order execution — NEXT_BAR_OPEN_V1

LONG protective stop queued ve next open'da marketable ise (`open <= stop`) fill `open` fiyatındadır. LONG take-profit marketable ise (`open >= TP`) fill yine `open` fiyatındadır. SHORT simetriktir. Market exit open'da önce çalışır; aynı bardaki eski resting orders artık uygulanmaz.

Intrabar aynı 15m OHLC içinde TP ve SL birlikte crossed ise `ambiguityPolicy` kullanılır; intrabar sıra uydurulmaz. `CONSERVATIVE` stop, `OPTIMISTIC` TP seçer. `EXCLUDE` v1 generic simulator'da fail-fast'tir.

## Fixed TP/SL legacy adapter

`FixedTpSlPolicyAdapter` yeni TP/SL matematiği yazmaz. Entry T0 current-safe ATR kullanarak existing `tp_sl.price_levels_for_scenario()` ile level üretir ve existing legacy semantics'e parity sağlar. Resting execution mode `FIXED_TPSL_LEGACY` olarak ayrıdır.

Parity kapsamı:

- TP-only
- SL-only
- no-hit/time-stop
- same-bar conservative
- same-bar optimistic
- gap-through-stop
- gap-through-TP
- T0 signal candle exclusion
- ATR source T0

Unknown scenario key hard-reject edilir; silent config field kabul edilmez. Caller-owned scenario mapping initialization sırasında defensive copy + immutable mapping olarak freeze edilir; external mutation policy hash/level drift yaratamaz.

## Intrabar TP/SL event timestamp semantiği

15m OHLC içinde TP/SL seviyesinin mumun hangi saniyesinde vurulduğu bilinmez. `executionPhase=INTRABAR` event'lerinde Stage7, existing `tp_sl.py` parity convention'ını koruyarak `executionTimeMs` alanını ilgili candle close-boundary/observation zamanına bağlar. Bu değer tick-level exact fill timestamp iddiası değildir; gerçek intrabar sıra/zaman uydurulmaz. Generic bar-open fills ise exact `bar.openTimeMs` taşır.

## Policy'ler

### NO_OP_V1

Entry'den track end'e HOLD. Final gross return Stage5 T+240 `currentReturnPct` ile eşleşir.

### FIXED_TPSL_PARITY_V1

Explicit fixed TP/SL scenario'yu legacy motor contract'ına göre replay eder. Grid search/optimization yoktur.

### ScriptedPolicy

Sadece execution semantics/regression testleri için deterministic action timeline sağlar. Frozen fixture'da:

- `SCRIPTED_EXIT_T30`
- `SCRIPTED_PARTIAL_T30_EXIT_T60`
- `SCRIPTED_LONG_EXIT_SHORT_ENTRY`

kullanılır.

## Action/state contract

V1 actions:

```text
HOLD
EXIT_LONG
SET_LONG_STOP
SET_LONG_TAKE_PROFIT
TAKE_PARTIAL_LONG
ENTER_SHORT
EXIT_SHORT
SET_SHORT_STOP
SET_SHORT_TAKE_PROFIT
```

Contradictory actions hard-error: HOLD+başka action, duplicate stop/TP, EXIT_LONG+partial, EXIT_LONG+ENTER_SHORT instant flip, full exit+aynı-side resting update.

Position state machine:

```text
LONG_OPEN → FLAT → optional SHORT_OPEN → FLAT
```

LONG exit otomatik SHORT üretmez. LONG re-entry ve SHORT→LONG v1'de yoktur. Multiple/hedged simultaneous position yoktur.

## Partial accounting

LONG partial fraction initial position fraction'ına göre ölçülür.

```python
realized_component = fraction_closed * (exit_price / entry_price - 1) * 100
```

Final gross return tüm realized components + kalan final close component toplamıdır. Partial market-size action next bar OPEN'da execute edilir; aynı decision'daki resting-order updates market-size execution'dan sonra active olur.

## Scripted SHORT support

Architecture preferred scope ile scripted SHORT leg destekler, fakat hiçbir gerçek/research short karar policy'si Stage7 paketinde yoktur. `ENTER_SHORT` yalnız FLAT state'te, LONG kapandıktan sonra ve `LONG_SHORT + allow_short` config ile mümkündür. SHORT entry/exit next-bar-open ve stop/TP replay'i actual Stage4 OHLC üzerinden yapılır; Stage6 `futureShortMfe` execution input'u değildir.

## Costs / leverage / funding

Primary metric unlevered price return yüzdesidir. Default `ZERO` cost model. Test robustness için explicit `FIXED_BPS` model vardır; user-supplied entry/exit bps dışında fee/slippage uydurulmaz. Leverage/margin/liquidation Stage7 core'a dahil değildir. Funding realized payment history olmadığı için `fundingCostIncluded=false`. 1m validation `NOT_REPLAYED_1M`.

## Durable artifact integrity

Event/simulation stores idempotent'tir. Same ID + same payload `ALREADY_WRITTEN`, same ID + different payload hard error.

Durable loader şunları source'tan yeniden doğrular:

- deterministic event sequence/id
- Stage4 entry anchor
- policy decision exact metadata/action schema
- decision→next-bar market/partial/short-entry fills
- decision→resting-order update price binding
- generic marketable gap fill == current bar open
- intrabar TP/SL fill == active order price
- source bar gerçekten order'ı cross ediyor mu
- same-bar both-hit configured ambiguity policy parity
- simulation gross return event fills'dan yeniden hesaplanabiliyor mu
- leg summary chronology, side sequence, gross total ve final exit parity
- forced track-end close final Stage4 analysisPrice/time
- source SHA binding ve canonical summary reconstruction

## Evaluation semantics

Evaluation policy'yi yeniden execute etmez. Completed simulation ve Stage6 label'ı join eder. Metrics policy ranking değildir; per-simulation descriptive context'tir:

- `grossReturnPct`
- `t0FinalMfePct`
- `captureRatioVsFinalMfe` (T0 final MFE > 0 ise)
- decision-time `postExitRemainingLongMfePct` / `postExitRemainingLongMaePct`
- `finalPeakAlreadyObservedAtExit`
- `futureAdditionalMfeAfterExitPctPoints`

Evaluation anchor decision-time label semantics'idir; execution-time open reference için Stage6 close-based label yeniden kullanılmaz.

## Frozen fixture

`fixtures/post_entry_stage7_policy_simulator_v1/` source artifact'leri kopyalamaz; Stage4/5/6 SHA'larına bağlanır. Beş deterministic policy simulation, events, evaluations ve summary içerir.

## Bilinen sınırlamalar

1. `EXCLUDE` same-bar ambiguity complete PnL simulation record'una dönüştürülmez; fail-fast. Conservative ve optimistic legacy parity testlidir.
2. Partial accounting v1'de LONG için tam desteklidir; SHORT partial action yoktur.
3. Scripted SHORT execution vardır, gerçek short rule/policy yoktur.
4. LONG re-entry ve SHORT→LONG yoktur.
5. 1m intrabar replay yoktur; 15m OHLC ordering uydurulmaz.
6. Default fee/slippage zero; funding/leverage/liquidation yoktur.
7. Policy exception/invalid action silent HOLD'a düşmez; fail-fast. Batch FAILED-record continuation ayrı enhancement olabilir.
8. Evaluation decision-time Stage6 labels kullanır; execution-open opportunity labels için ayrı raw-bar evaluation gerekir.
9. Stage7 policy optimization, grid search, ranking veya train/test split yapmaz.

## Sonraki aşama

Stage8 Analysis Lab: `X = Stage4 + Stage5`, `Y = Stage6`, `SIM = Stage7`. Hypothesis analysis → rule freeze → Stage7 replay → unseen holdout sırası korunmalıdır.

## Stage 7A — durable source-binding hardening

Stage7A does not change execution output. Durable event/simulation loaders additionally enforce orphan-event rejection, deterministic simulation/decision IDs, Stage4 T0 identity binding, current execution-config binding, exact event/source decision clocks, all-event metadata future leakage protection, initial-entry exact state and exact `POSITION_CLOSED`↔preceding-fill reconciliation. See `docs/POST_ENTRY_07A_Durable_Simulation_Event_Source_Binding_Hardening.md`.
