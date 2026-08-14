# Release B Implementation Report — LONG Entry Isolation + Role Policy OBSERVE

## 1. Release outcome

Release B implements two deliberately separate changes:

1. The frozen PROD-4 union is applied only to the LONG-entry consumer. A hit can suppress LONG admission and the independent LONG lifecycle, but it cannot delete the canonical candidate, stop post-entry tracking, or remove the candidate from the reverse-short source universe.
2. The role-lifecycle policy is implemented in `OBSERVE` mode only. It records desired interventions and simulates their counterfactual paths, while every production-facing effective decision remains `PASS_THROUGH`.

This release does **not** approve or implement any role-policy class for production enforcement. Release C remains blocked until the pre-registered, untouched validation and class-specific promotion gates are complete.

The release chain is therefore:

```text
Release A — Research V0 frozen (commit c9aff03)
        ↓
Release B — PROD-4 LONG isolation + Role Policy OBSERVE
        ↓
Untouched clustered validation (not opened)
        ↓
Class-by-class evidence promotion (no class promoted)
        ↓
Release C — separately reviewed ENFORCE canary (out of scope)
```

## 2. Canonical candidate and consumer architecture

The canonical market observation is the immutable root of all consumer branches:

```text
CANONICAL CANDIDATE / MARKET EPISODE
              │
       ┌──────┼───────────────────┐
       │      │                   │
       ▼      ▼                   ▼
 LONG ENTRY   POST-ENTRY          REVERSE-SHORT
   BRANCH     TRACKING              BRANCH
       │      │                   │
   PROD-4     MFE / MAE           own reversal logic
       │      path/structure      (forked before LONG policy)
 ROLE POLICY
  OBSERVE
       │
 independent LONG lifecycle/view
```

The canonical observation owns:

- `candidateObservationId` and `candidateObservationVersion`;
- `marketEpisodeId`, bound to the base/canonical lifecycle signal identity when available;
- raw features, market structure, and post-entry features;
- separate `longEligibility`, `reverseShortEligibility`, visibility, and isolation sidecars.

The two clocks are intentionally different. `candidateObservationTimeMs` is the validated scanner analysis time and is the timestamp for every policy-path evaluation. `signalTimeMs` is the canonical market-episode/original-outcome anchor. A valid episode requires `signalTimeMs <= first candidateObservationTimeMs`; their difference is persisted as policy-observation lag and never backdates a policy decision. Batch rows whose candidate observation time disagrees with the row's effective analysis time are retained for audit but marked invalid and excluded from evidence.

Policy-path price is aligned to the observation clock as well. A live `currentPrice` is evidence-eligible only when `currentPriceObservedAtMs == candidateObservationTimeMs`; an un-timestamped or misaligned live price is retained for telemetry but excludes the episode from evidence and blocks promotion. Historical/batch rows may use `analysisPrice` only when the observation time equals the batch effective time. Every path event persists `policyObservationPriceSource` and its price-time quality. A hypothetical entry price is the price on the exact raw-CONFIRMED pass event, never the canonical signal price or a stale first-scan analysis price.

The implementation preserves these invariants:

```text
LONG rejection != canonical candidate deletion
LONG rejection != base lifecycle deletion
LONG rejection != post-entry tracker deletion
LONG rejection != reverse-short suppression
```

The reverse-short source view and raw view contain the complete canonical source universe. The LONG view contains only candidates whose effective PROD-4 LONG eligibility is true. Role policy does not affect view membership in Release B because it remains OBSERVE-only.

### Authoritative additive views

Serialized scanner and historical artifacts include a `views` sidecar with deterministic references into the sibling canonical `results` collection:

- `rawCandidates` — all canonical candidates;
- `longEntryResults` — candidates eligible for LONG entry;
- `longSuppressedResults` — explicit LONG rejections;
- `reverseShortSourceResults` — all canonical candidates.

Each reference contains the canonical `resultIndex` plus `candidateObservationId` as an identity check. Full rows are not duplicated. Live terminal output uses the LONG-entry view, while archival/research output retains the raw canonical collection.

## 3. Frozen PROD-4 LONG-entry contract

### Scope and union

```text
consumerScope = LONG_ENTRY_ONLY

FOUR_FILTER_FLAG =
    Conservative
 OR M2
 OR PathExtreme
 OR FastRelMismatch
```

The four filter identifiers and predicates are frozen exactly as follows.

### 3.1 `Conservative`

```text
Conservative = Conservative.P0 OR Conservative.P1

Conservative.P0 =
    relativeVolume15m >= 3.0
AND setupType == MOMENTUM_BELOW_RESISTANCE
AND recoveryFromRecentLowAtr >= 1.0

Conservative.P1 =
    abs(openInterestChange1hPct) >= 2.0
AND spotConfirmation IN {NO_SPOT_PAIR, WEAK, ABSENT}
AND normalizedMove1h >= 1.2
```

The causal recovery feature is frozen as:

```text
recentLow45m =
    min(low) over the latest 3 contiguous, valid, fully closed 15m candles
    whose tail ends at the signal candle close

recoveryFromRecentLowAtr =
    (signalPrice - recentLow45m) / atr14_1h
```

### 3.2 `M2`

```text
priceChange1hPct >= 5.0
AND takerBuyShare1hPct <= 51.0
AND spotConfirmation IN {NO_SPOT_PAIR, WEAK, ABSENT}
```

### 3.3 `PathExtreme`

```text
priceChange45mPct >= 4.0
AND rolling1hMomentumDelta30mPctPoints <= -1.0

momentum1hNowPct = return(C[t], C[t-4])
momentum1h30mAgoPct = return(C[t-2], C[t-6])
rolling1hMomentumDelta30mPctPoints = momentum1hNowPct - momentum1h30mAgoPct
```

`-1.0` is one percentage point. The frozen PathExtreme metric uses seven
contiguous, fully closed causal 15-minute candles. The separate research
telemetry `nonOverlapping30mAccelerationPctPoints = last30mPct - prior30mPct`
is retained but is not consumed by PathExtreme.

### 3.4 `FastRelMismatch`

```text
priceChange1hPct >= 6.5
AND priceChange45mPct >= 4.5
AND takerBuyShare1hPct < 51.0
AND spotToFuturesRvolRatio < 1.10

spotToFuturesRvolRatio = spotRvol15m / futuresRvol15m
```

When the existing futures 15-minute RVOL field is named `relativeVolume15m`, it is the supported denominator fallback. Both values and the ratio must be positive and finite.

There is intentionally no open-interest branch in `FastRelMismatch`. The previously researched alternative involving `openInterestChange1hPct >= 1.0` is forbidden by the manifest and is not part of PROD-4.

### 3.5 Missing-data behavior

Missing or invalid required data makes only the affected pattern `false`:

- missing `Conservative.P0` input → P0 is false;
- missing `Conservative.P1` input → P1 is false;
- missing `M2` input → M2 is false;
- unavailable/gapped/non-causal path data → PathExtreme is false;
- unavailable/non-positive/non-finite spot RVOL, futures RVOL, or ratio → FastRelMismatch is false.

No missing-data condition deletes a candidate or makes another filter true.

### 3.6 PROD-4 enforcement switch

`PROD4_LONG_ENTRY_ENABLED` is the independently versioned operational kill switch:

- default: disabled/fail-open;
- enabled: a PROD-4 hit makes `longEligibility.eligible = false`;
- disabled: desired hits are still observed, but effective LONG eligibility is fail-open/pass-through;
- invalid switch value: disabled/fail-open;
- neither state affects canonical retention, post-entry tracking, or reverse-short input.

Desired and effective filter decisions are persisted separately, including `desiredRejectedBy`, `rejectedBy`, rejection reasons, and `longSuppressionContext`.

### 3.7 Historical parity release gate

The original two frozen backtest blocks have been reduced to the outcome-free
pre-entry regression fixture
`fixtures/prod4_historical_preentry_v1.json`. The fixture contains all 374
lifecycle identities and only the production inputs required by PROD-4. Its
source archive, lifecycle-history member, and candidate-context member hashes
are pinned in `ROLE_POLICY_OBSERVE_RELEASE_MANIFEST.json`; the external ZIPs are
not required when the automated gate runs.

The gate replays the production evaluator and reproduces 67 reject and 307 pass
overall, with `PathExtreme = 6`; Block A is 36/220 rejects with
`PathExtreme = 3`, and Block B is 31/154 rejects with `PathExtreme = 3`.
`rolling1hMomentumDelta30mPctPoints` is not stored as a trusted fixture output: the replay derives
it through the same production helper from frozen `momentum1hNowPct` and
`momentum1h30mAgoPct`. A future semantic change therefore changes the replay
counts and breaks the release gate. Synthetic rows cannot satisfy the gate.

The operational switch remains disabled/fail-open by default. Completing this
bookkeeping gate does not itself enable PROD-4 or change any production runtime
decision.

## 4. Independent LONG lifecycle

The LONG lifecycle consumes canonical observations after PROD-4 evaluation, but it is not the canonical/base market lifecycle:

- admission requires effective `longEligibility.eligible = true`;
- an explicit LONG rejection blocks or closes only the LONG lifecycle;
- the canonical market episode remains available to post-entry and reverse-short consumers;
- LONG identity is anchored to `candidateObservationTimeMs`, while the canonical market episode signal time remains separate telemetry;
- role policy raw/effective statuses remain separated; in OBSERVE, raw status passes through unchanged.

Live LONG state and history stores carry strict identity headers. A non-empty store with a missing or mismatched candidate, PROD-4, enforcement-switch, eligibility, or lifecycle identity is rejected before mutation. This prevents silent mixing across semantic versions.

## 5. Shared causal role-lifecycle kernel

Research export and policy observation call the same pure kernel. A separate production classifier is not maintained:

```text
Market Structure Research ─┐
                           ├── RoleLifecycleKernel.evaluate(...)
Role Policy OBSERVE ───────┘
```

The kernel is decision-neutral, network-free, and causal. Evidence after `analysisTimeMs` is excluded and counted. The frozen Research V0 projection and all of its pre-existing fields remain byte-equivalent and keep their frozen hashes. Release B adds an explicitly namespaced, allowlisted shared-kernel extension inside the research context; it does not claim that the containing schema is closed to additive expansion.

### 5.1 Orthogonal state dimensions

The primary stage and contestation state are independent:

```text
roleLifecycleStage:
    FRESH_UNPROVEN
    NEW_ROLE_UNCONFIRMED
    NEW_ROLE_RETESTED
    NEW_ROLE_CONFIRMED
    ESTABLISHED_CURRENT_ROLE
    FAILED_CURRENT_ROLE

contestationState:
    NORMAL
    HEAVILY_CONTESTED

roleResolutionState:
    FAILED
    VALIDATED
    PENDING_VALIDATION
```

`HEAVILY_CONTESTED` is not an invalidation class. It is orthogonal telemetry and maps to `OBSERVE_ONLY` in policy decisions.

### 5.2 Frozen semantic predicates

Key frozen rules include:

- `successfulReactionCount` is the causal count of `REACTION_CONFIRMED` entries whose `resolvedAtMs <= analysisTimeMs`; only when reaction history is absent may the explicit `successfulReactionCount` field be used. `reactionCount` is never substituted.
- historical interaction is the OR of pre-current-role touch, reaction, break, and reclaim counters.
- a transition-timestamp touch is not a retest; post-role evidence must be strictly later than `currentRoleSinceMs`.
- hard invalidation is explicit invalidation, a broken support/resistance zone state, directional `BROKEN`, or the last causal lifecycle event being a break without a later reclaim/flip.
- current-role flips/reclaims are derived from causal structural events, with event-derived role winning any snapshot disagreement.
- a reclaim opens a new role episode even when the role label remains SUPPORT or RESISTANCE.

Directional validation uses an explicit normalizer instead of literal enum equality:

```text
SUPPORT, ACTIVE_SUPPORT, RECLAIMED_SUPPORT, FLIPPED_TO_SUPPORT
    → SUPPORT

RESISTANCE, ACTIVE_RESISTANCE, RECLAIMED_RESISTANCE, FLIPPED_TO_RESISTANCE
    → RESISTANCE

otherwise → NONE
```

`VALIDATED` requires a confirmable stage and `directionalStateResolvesToRole(directionalState) == currentRole`. Zone-state normalization is kept separate and cannot itself provide directional validation.

### 5.3 Signed support selector

Only geometrically relevant downside support is eligible:

```text
currentRole == SUPPORT
AND not WRONG_SIDE
AND 0 <= signedDistancePct <= 3.0
```

Inside-zone distance is zero. The deterministic selector order is:

1. signed distance ascending;
2. inside-zone priority;
3. timeframe priority (`1h = 0`, `15m = 1`);
4. `zoneId` only as the final deterministic fallback.

The policy artifact also retains candidate count, alternate support, conflict reasons, nearest 15m support, nearest 1h support, and per-stage reachability. A failed stage remains selector-reachable when its causal current role is SUPPORT; dead branches are explicitly reported.

## 6. Role Policy OBSERVE contract

The policy decision pipeline is explicit:

```text
roleLifecycleStage + contestationState
        ↓
desiredDecision
        ↓
class-specific evidence gate
        ↓
effectiveDecision
```

Initial desired mapping:

| State | Desired decision | Release B effective decision |
| --- | --- | --- |
| `ESTABLISHED_CURRENT_ROLE` | `PASS` | `PASS_THROUGH` |
| `NEW_ROLE_CONFIRMED` | `PASS` | `PASS_THROUGH` |
| `NEW_ROLE_RETESTED` | `PASS` | `PASS_THROUGH` |
| `NEW_ROLE_UNCONFIRMED` | `FORCE_WATCH` | `PASS_THROUGH` |
| `FRESH_UNPROVEN` | `FORCE_WATCH` | `PASS_THROUGH` |
| `FAILED_CURRENT_ROLE` | `REJECT` | `PASS_THROUGH` |
| any stage + `HEAVILY_CONTESTED` | `OBSERVE_ONLY` | `PASS_THROUGH` |

Hard invariants:

```text
IF evidenceGateStatus != PASSED
THEN effectiveDecision = PASS_THROUGH

IN Release B:
effectiveDecision = PASS_THROUGH for every observation
policyStatusCap = NONE
```

Even a supplied `PASSED` evidence record cannot enforce an action in this package. Any mode other than `OBSERVE` raises a configuration error. Generic action gates (`FORCE_WATCH` or `REJECT`) are not accepted: only the exact class hypothesis identity can be audited, and cross-class evidence reuse is forbidden.

The raw classifier status is immutable telemetry. A future status cap would be a separate policy output; no raw status is mutated in Release B.

## 7. FORCE_WATCH policy-path simulation

The path reducer evaluates every scanner observation and keeps one canonical episode per market episode. It distinguishes three anchors:

1. canonical/original signal entry — opportunity context only;
2. first actual FORCE_WATCH block — `rawStatus == CONFIRMED` while desired decision is `FORCE_WATCH`;
3. hypothetical delayed entry — a later pass decision with `rawStatus == CONFIRMED`.

`firstPolicyPassAtMs` is release telemetry, not an entry anchor. A release may occur while raw status is still WATCH; the hypothetical entry waits for a later pass plus raw CONFIRMED. The following durations are separate:

- `watchDurationMinutes = firstPolicyPassAtMs - firstForceWatchBlockAtMs`;
- `timeToHypotheticalEntryMinutes = firstHypotheticalEntryAtMs - firstForceWatchBlockAtMs`;
- `postReleaseWaitMinutes = firstHypotheticalEntryAtMs - firstPolicyPassAtMs`.

Release reason and identity telemetry includes:

- `policyReleaseReason`;
- `releaseSupportId`;
- `sameSupportAtRelease`, compared with the support that caused the first FORCE_WATCH block;
- explicit distinction among role confirmation/retest, support change, no applicable support, selector fallback, contestation, and research-data error.

An episode permits at most one hypothetical entry and one delayed 4-hour outcome. Later re-entry into FORCE_WATCH cannot inflate sample size. Natural non-release/non-entry is distinct from end-of-data censoring.

Once a hypothetical entry exists, its outcome window is always:

```text
[firstHypotheticalEntryAtMs,
 firstHypotheticalEntryAtMs + 4h]
```

Subsequent scanner lifecycle closure does not truncate that trade. Only unavailable or incomplete market data makes it `POLICY_OUTCOME_CENSORED`.

## 8. Counterfactual outcomes

Each eligible episode can carry:

### Static original-entry outcome

- `MFE_FROM_SIGNAL`, `MAE_FROM_SIGNAL`;
- TP3-before-SL3 / SL3-before-TP3;
- MFE ≥ 1, MFE ≥ 3;
- MAE ≤ -5, MAE ≤ -10.

An admission-time desired REJECT needs only this original-entry counterfactual. Its fixed signal-time-plus-four-hour window may mature while the scanner lifecycle is still open; it does not wait for lifecycle closure. This preserves rejected-opportunity telemetry without turning the desired REJECT into a production action.

### FORCE_WATCH intervention baseline

The primary FORCE_WATCH baseline starts exactly at `firstForceWatchBlockAtMs` and `firstForceWatchBlockPrice`. The signal-time outcome cannot be substituted for this intervention anchor.

### Delayed-entry outcome

- `MFE_FROM_HYPOTHETICAL_ENTRY`, `MAE_FROM_HYPOTHETICAL_ENTRY`;
- TP3-before-SL3 / SL3-before-TP3;
- MFE ≥ 1, MFE ≥ 3;
- MAE ≤ -5, MAE ≤ -10.

The delayed outcome's `entryTimeMs` and `entryPrice` must exactly equal `firstHypotheticalEntryAtMs` and `firstHypotheticalEntryPrice`.

### Before-release opportunity telemetry

- MFE/MAE before policy pass;
- TP1/TP2/TP3 touched before pass;
- expected/evaluated candle counts and explicit path-quality status.

Unavailable pre-release path flags remain null and are excluded, rather than silently treated as false.

Fifteen-minute OHLC data can identify an entry-anchored outcome only when the anchor is on the causal 15-minute grid. A live FORCE_WATCH block or delayed entry that occurs inside a candle is never silently rounded backward or forward. Without separately available intrabar market data, the episode is marked `INTRABAR_MARKET_DATA_REQUIRED`, remains in path/telemetry artifacts, is excluded from evidence, and blocks live promotion. Aligned batch/offline anchors continue through the frozen 15-minute outcome contract.

## 9. Action-specific validation contract

The three primary hypotheses are frozen independently:

```text
FRESH_UNPROVEN_FORCE_WATCH
NEW_ROLE_UNCONFIRMED_FORCE_WATCH
FAILED_CURRENT_ROLE_REJECT
```

### 9.1 FORCE_WATCH endpoint

The primary estimand is a paired, same-episode comparison:

```text
first FORCE_WATCH block outcome
vs
hypothetical delayed-entry outcome
```

The primary endpoint is delayed-minus-baseline TP3-first improvement. Original-entry and Established/all-applicable cohorts are secondary contextual reports, not substitutes for the paired intervention test.

Guardrails/reporting include:

- both arms' TP3-first and SL3-first rates over decisive N;
- both arms' MFE ≥ 1/3 and MAE ≤ -5/-10 over complete outcomes;
- winner missed before release;
- MFE3 sacrifice;
- paired GOOD sacrifice (`TP3_FIRST OR MFE_GE_3`);
- paired BAD capture (`SL3_FIRST OR MAE_LE_NEG_5`);
- release rate, hypothetical-entry rate, and the three timing distributions.

A natural no-entry after a baseline BAD episode counts as BAD captured. A natural no-entry after baseline GOOD counts as GOOD sacrificed. Censored/unresolved paths are excluded from those paired denominators and reduce coverage.

### 9.2 REJECT endpoint

`FAILED_CURRENT_ROLE_REJECT` is frozen as an admission-only intervention. Its class cohort and the `ALL_APPLICABLE_CANDIDATES` admission/superset universe require a bound canonical signal anchor, valid timing/price/selector quality, and `policyObservationLagMs == 0` (`startedAtMs == signalTimeMs`). A first FAILED observation discovered after the canonical signal is retained as `LAGGED_FIRST_OBSERVATION_NOT_ADMISSION` dynamic/late telemetry, but it cannot enter the FAILED admission class or its sacrifice/capture universe. Later dynamic FAILED observations likewise remain telemetry and cannot be reused as evidence for the admission hypothesis. This zero-lag restriction does not apply to the paired FORCE_WATCH intervention, whose causal baseline is its actual first FORCE_WATCH block.

The primary endpoint is comparator-minus-class TP3-first rate. Validation reports TP/SL, MFE, and MAE arm rates for its contextual comparator. Axis-specific sacrifice/capture is valid only against the frozen, verified superset universe `ALL_APPLICABLE_CANDIDATES`:

- TP3, MFE1, MFE3 sacrifice numerators are class hits;
- SL3, MAE5, MAE10 capture numerators are class hits;
- every denominator is the matching axis count in that same frozen all-applicable universe.

Class outcome composition is reported separately and is not mislabeled as sacrifice/capture.

`ESTABLISHED_CURRENT_ROLE` is a disjoint contextual arm, so its rates are reported but it is never used as the sacrifice/capture denominator. The legacy pass-through cohort is unavailable until an exact tagged superset definition is frozen. REJECT promotion additionally requires frozen decisive, unique-symbol, and unique-symbol-day support for the comparator arm; a supported class with an underpowered comparator cannot pass.

### 9.3 Statistical design and locks

- primary bootstrap cluster: `symbol`;
- sensitivity cluster: `symbol-day`;
- default bootstrap iterations: 10,000;
- FORCE_WATCH power: paired empirical cluster simulation;
- REJECT power: empirical cluster simulation or frozen design-effect correction;
- family alpha: 0.05;
- power: 0.80;
- MDE: 5 percentage points;
- multiple testing: Holm correction across frozen primary hypotheses;
- offline outcome coverage: at least 95%, targeting 100% of eligible non-censored observations;
- live canary outcome coverage: at least 80%;
- temporal stability: deterministic four-day blocks; a block is eligible only at the frozen decisive-N threshold, and two adequately supported opposite-direction blocks fail promotion.

Before untouched validation opens, the evidence manifest must freeze:

- `requiredDecisiveN`;
- `requiredUniqueSymbolN`;
- `requiredUniqueSymbolDayN`;
- class-specific guardrail thresholds;
- canary minimum wall-clock, applicable-candidate N, and evaluable-outcome N;
- the exact tagged definition of the legacy pass-through comparator.

These requirements are currently intentionally null/unavailable, so all gates remain closed.

An `UNTOUCHED` run is metadata-only while these locks remain unresolved. Its status is `BLOCKED_PREREG_NOT_READY`; it must not inspect policy episodes, request outcome candles, execute bootstrap, or emit hypothesis results. This prevents accidental peeking while the power counts, comparator definition, and guardrails are still unfrozen.

## 10. Persistent artifacts and identity controls

### Live sidecars

- `long_scanner_state.json`;
- `long_signal_history.json`;
- `role_policy_live_episodes.json`;
- `role_policy_live_observations.jsonl`;
- `role_policy_live_counterfactual_outcomes.json`;
- `role_policy_live_validation.json`.

Live role-policy episode/outcome stores pin the policy version/mode/hash, evidence version/hash, shared-kernel version/hash, candidate identity version, market-episode identity version, and schema versions. Non-empty stores with missing or mixed identity fail before reduction.

Initial lifecycle snapshots use a context-aware compact metadata reference: an additive Release-B identity family is copied into the nested snapshot only when that snapshot actually carries the corresponding candidate, PROD-4, LONG, shared-kernel, or role-policy sidecar. Full identities remain authoritative in run metadata and dedicated artifact/store headers. This preserves the frozen bounded-snapshot contract without dropping audit identity from applicable candidates.

### Historical/batch artifacts

- `scan_results.json.views`;
- `timeline.jsonl[*].views`;
- `long_lifecycle_history.json`;
- `role_policy_observations.jsonl`;
- `role_policy_episodes.jsonl`;
- `role_policy_counterfactual_outcomes.jsonl`;
- `role_policy_validation.json`.

The observation stream preserves every evaluation, selected/alternate support telemetry, desired/effective decisions, gate identity, raw status, hypothetical status, and semantic hashes.

## 11. Backward compatibility and parity boundary

Research V0 was frozen and committed before Release B. Its frozen projection and pre-existing fields remain byte-equivalent. Release B's explicitly namespaced/allowlisted extensions have independent semantic hashes and are excluded from the legacy scanner config-hash projection. The frozen legacy config hash is pinned in `ROLE_POLICY_OBSERVE_RELEASE_MANIFEST.json`.

Parity means:

```text
all pre-existing production fields
and pre-existing event/list ordering
are byte-equivalent
```

Approved additive result fields, summary counts, and the top-level `views` sidecar are excluded from that comparison. The entire serialized artifact is not expected to be byte-identical because the new audit/research fields are intentionally present.

## 12. Safety locks and explicit out-of-scope work

Release B hard-locks the following:

- role-policy mode is `OBSERVE`;
- role-policy enforcement is unavailable in code;
- every effective role-policy decision is `PASS_THROUGH`;
- no class is promoted;
- untouched validation may not open;
- required cluster-aware sample counts remain null;
- the legacy pass-through comparator is unavailable until its exact definition and row tag are frozen;
- `HEAVILY_CONTESTED` cannot reject;
- dynamic REJECT evidence cannot promote the admission hypothesis;
- policy-version changes cannot reshuffle canary cohorts because cohort identity uses the independent rollout salt;
- canary assignment/ramp utilities are research primitives only; Release C execution is absent.

The following remain out of scope and require a separate review/release:

- opening or analyzing the untouched validation dataset;
- filling power/sample requirements from untouched data;
- promoting any FORCE_WATCH or REJECT class;
- applying a production WATCH cap;
- blocking LONG admission through role policy;
- closing an existing lifecycle because of role policy;
- executing 5%/25%/50%/100% canary ramps.

## 13. Verification matrix

Release acceptance is covered by focused and regression suites for:

- exact PROD-4 boundaries, missing data, causal path derivation, and forbidden OI alternative;
- switch fail-open behavior and strict live-store identities;
- raw/LONG/suppressed/reverse-short view membership;
- canonical/post-entry/reverse-short isolation under PROD-4 ON/OFF;
- shared-kernel causality, normalization, stage predicates, reachability, geometry, tie-breaks, and research/policy parity;
- role-policy OBSERVE invariants and class-specific gate identities;
- release-vs-entry timing, one-entry identity, natural no-entry, and closure-independent delayed outcomes;
- TP/SL, MFE, MAE, GOOD sacrifice, and BAD capture denominators;
- clustered bootstrap, Holm correction, coverage, block stability, stable canary buckets, and evidence locks;
- legacy config hash and pre-existing serialized-field/event-order parity.

The machine-readable release manifest and its dedicated regression test are the final identity/safety boundary for this release.
