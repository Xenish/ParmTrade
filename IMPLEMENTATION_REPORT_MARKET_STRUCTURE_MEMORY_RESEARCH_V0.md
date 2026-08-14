# Market Structure Memory & Role Semantics Research V0

## Outcome — corrective architecture 1.1 refreeze

The implementation adds an additive `marketStructureResearch` surface. The
existing Market Structure Engine, S/R selectors, FVG classifier,
`targetAwareStructure`, scanner scores, setup type, candidate eligibility,
Decision Engine and TP/SL paths are unchanged.

Research classification is built only after the existing projected snapshot.
Coverage/macro/role exceptions and ordinary extended-range acquisition errors
produce research `ERROR`/`PARTIAL` telemetry without changing the existing
`marketStructureStatus` or payload. A global quota-emergency still terminates
the run under the pre-existing safety policy; it is not swallowed by research.

This revision corrects the original V0 implementation across acquisition,
coverage, classification and timestamp architecture. Acquisition boundaries are
not reused as lifecycle search-policy boundaries, the first grid candle that
contains an unaligned listing timestamp is retained, naturally empty requested
ranges are representable as complete, and role timestamps are joined by the
research layer from explicit serialized pivot/zone/event fields rather than
decoded from IDs. Macro positive evidence is separated from interpretable
absence, a flip retest is not a validated flip without a later reaction,
post-role evidence is keyed to touch time, and batch export contains one
canonical signal-time row per lifecycle.

Revision 0.9 retains the timestamp-hook removal from the production Market Structure
engine entirely. Explicit role timestamps are now joined inside the research
layer from the engine's already-serialized pivot, zone and structural-event
fields. Consequently `market_structure/engine.py`, the existing S/R state
machine and the existing FVG path have a zero diff.

The completed research surface is re-frozen as Market Structure engine
`1.5.9`, schema `1.16`, projection `2.7-shadow` and research
`1.1-shadow`. The version bump binds the audited strict legacy-directional
contract and the additive lifecycle-memory surfaces; it does not broaden
legacy directional selector membership.

## Implemented contracts

- Four explicit research feature flags, disabled by default in production and
  unused by production consumers even when explicitly enabled.
- Extended acquisition is additive to the legacy 15m/1h feeds. Batch mode loads
  an immutable run-wide range once per symbol/timeframe and slices it causally
  per lifecycle. Single historical/live analysis performs separate cached 1h
  180-day and 4h listing-range requests. Acquisition request/actual bounds,
  source, status, fallback, errors and bar counts are persisted separately from
  lifecycle policy bounds. Live/single analysis also acquires the declared
  30-day research 15m window instead of treating the smaller production fetch
  limit as equivalent coverage.
- A separate Historical Level Registry replays strictly closed 1h pivots and
  S/R over the configured 180-day horizon, merges them only into the research
  kernel and leaves the policy kernel on the native snapshot. This is
  **180-day historical 1h structural memory**, not a general solution to the
  30-day local-memory boundary: 15m S/R remains limited to the configured
  30-day recent window and no extended 15m registry exists in this revision.
- Unknown listing metadata causes 4h acquisition to request the longest
  available range from epoch. It remains positive-evidence-only unless the
  returned prefix can be proven exhaustive. A known, unaligned listing is
  floored to the containing timeframe candle for acquisition while the exact
  `listingStartMs` remains separately persisted.
- A run-wide cache acquisition range and the causal slice actually consumed by
  a lifecycle are persisted separately. Post-analysis bars may exist in the
  batch cache range, but are excluded before research and explicitly reported
  as `postAnalysisDataConsumed=false`.
- Timeframe coverage for 15m/1h/4h has policy-requested, effective-requested,
  actual, expected-end and coverage-end boundaries. Missing prefix/internal/
  suffix intervals, malformed duration, epoch misalignment, policy/listing/data
  truncation and future leakage are explicit. `requestedRangeComplete` requires
  an exact causal interval sequence through the lifecycle boundary.
- A requested interval with zero naturally expected completed candles is
  `AVAILABLE` with zero bars, not a data-missing range. This allows genuinely
  young exhaustive listings to enter `LISTING_LIMITED` without inventing a
  historical void.
- Policy-boundary application, known policy truncation and listing-boundary
  application are separate fields. With unknown listing metadata, 1h remains
  policy-bounded and 4h requests longest available history, but neither can be
  presented as exhaustive-from-listing.
- Observed historical high/low and entry/TP1/TP2/TP3/TP5 relations are computed
  strictly before the signal candle. A 4h candle containing that 15m signal is
  replaced by the already-known 1h/15m tail. The signal candle is the explicit
  expected 15m grid boundary and cannot drift to the latest available older
  candle. A bounded high is never called ATH; `allTimeHighKnown` requires
  exhaustive listing history, an exact signal candle and gap-free observed
  history through the signal start.
- Independent historical price-coverage corridors with 0–30, 30–60, 60–90 and
  90–180 day buckets and distinct episode counts. Aggregate 30–180d episode
  count is computed across the whole interval, so one continuous visit crossing
  a bucket boundary is not counted twice.
- Coverage certainty is proven on each age bucket's own expected 1h grid. A
  missing 90–180d prefix does not censor a complete 30–60d bucket, while the
  aggregate 30–180d absence/count remains unknown until all three older
  buckets are complete. Positive observations on incomplete buckets retain
  explicit observed lower bounds; canonical counts and first/last timestamps
  remain null rather than being presented as exact totals.
- Observed history is stitched causally across `4h -> 1h -> 15m`. The signal
  candle and every coarser candle containing it are excluded; only completed
  finer candles are appended. `observedHistoryCompleteThroughSignalStart`
  prevents edge-of-map and price-discovery labels when the final pre-signal
  tail is missing or gapped.
- Historical price coverage and macro target context distinguish positive
  evidence from interpretable absence. Canonical nested presence and count
  fields are uncertainty-aware: presence is `true` for directly observed
  positive evidence, `false` only for interpretable absence and null otherwise;
  totals are emitted only when the searched universe is complete. Every
  incomplete-range literal scan is retained separately in `...Observed`
  lower-bound fields and carries `absenceInterpretable=false` plus an explicit
  incomplete-range evidence status. The flattened TP3 export preserves the same
  contract and separate raw-observed columns.
- On a prefix-incomplete macro universe, a found reference still proves
  presence but cannot prove global nearestness or an exhaustive reference-ID
  list. Canonical nearest/list fields are therefore null until the macro range
  is complete; `nearestMacro*Observed` and `referenceIdsObserved` retain the
  useful observed lower-bound result and are exported separately.
- Raw-evidence macro registry from confirmed 1h/4h structural anchors. No macro
  score exists and every macro output is `actionable=false`, `researchOnly=true`.
- Macro pivots/interactions accept a prefix-incomplete range only for positive
  evidence when it has bars, no data/internal-gap error and a complete causal
  suffix. Negative macro absence is interpretable only when both 1h and 4h
  requested ranges are complete. Availability and reason are explicit per
  timeframe. A crossed level plus retest is recorded as retested;
  `VALIDATED_ROLE_FLIP_ZONE` and role mutation require a later reaction in the
  new role.
- Macro reaction windows stop at the next touch episode, timeframe gap or role
  crossing. Reaction counts are persisted by role, so a post-flip SUPPORT
  reaction cannot be credited to the former RESISTANCE role.
- A macro anchor's confirmation candle is excluded from post-formation touch
  evidence: the level only becomes observable at that candle's close.
- Macro target context for TP1/TP2/TP3/TP5.
- Conservative `StructureCoverageState` with persisted evidence and precedence.
  The legacy engine input and the independently acquired 30-day research range
  are separate evidence surfaces. A local positive obstruction may be mapped
  even from a partial legacy input because it is directly observed; a zero
  requires the legacy production payload's own 15m/1h history, contiguity and
  epoch-alignment diagnostics to be complete. The research 30-day fetch neither
  proves nor censors that local zero. Missing recent absence evidence or required
  negative extended coverage is `HISTORY_CENSORED`; a naturally short exhaustive
  listing without a stronger geometric state is `LISTING_LIMITED`; any qualified macro reference
  satisfies the Stage-10.2 macro-exists state (while resistance/support evidence
  remains separately measurable), and `TRUE_PRICE_DISCOVERY` requires
  exhaustive listing history plus entry above the observed pre-signal high.
  Listing age is not an invented minimum for price discovery: a young exhaustive
  listing may be `EDGE_OF_KNOWN_HISTORY` or `TRUE_PRICE_DISCOVERY` when the exact
  Stage-10 geometry holds. Positive local/macro evidence may still be reported
  under partial negative coverage; absence is never promoted to clear upside.
- A young, exhaustive listing with a proven macro reference remains in the
  macro re-entry state; listing limitation is used only when the required
  positive macro evidence is absent.
- Explicit level, current-role and interaction time axes are supplied through
  `RESEARCH_SERIALIZED_EXPLICIT_TIMESTAMPS_V2`. Origin pivot provenance and
  role-since provenance are persisted; no zone/pivot ID parsing exists and no
  production-engine parameter or collector exists. Per-level timestamp
  completeness is aggregated, and an incomplete sidecar makes research
  `PARTIAL` instead of silently falling back to a complete claim.
  `lastReactionAtMs` means the last confirmed reaction resolution, not a failed
  attempt.
- Broken zones retain their failed SUPPORT/RESISTANCE lifecycle role in the
  explicit timestamp collector. Their `currentRoleSinceMs` provenance no
  longer falls back through a contradictory `NONE_INACTIVE_ROLE` sidecar.
- Global and post-current-role counters, previous/current role transitions,
  nearest geometric levels and legacy directional rejection reasons are kept
  independently. `semanticAvailable` is derived from the semantic payload, not
  from directional state availability. A transition candle touch is not counted
  as a later retest.
- `historicalInteractionBeforeCurrentRole` is derived from events strictly
  before `currentRoleSinceMs`; the formation touch cannot manufacture an “old
  level/new role” classification. Reaction ownership uses touch time, preventing
  a pre-flip touch resolved later from leaking into post-role counters.
- Historical interaction includes pre-role touch, confirmed-reaction, break and
  reclaim lifecycle evidence; a structurally old level is not erased merely
  because its old-role history contains no touch record.
- Nearest geometric levels, legacy directional rejection evidence, bounded
  suppressed level lists and suppression summary.
- Versioned shadow role class and Directional V2 confidence, unused by all
  production consumers. Disabling Directional V2 nulls these fields in the
  canonical level payloads and both Stage-17 alias lists.
- Thread-safe historical candle cache with exact-key lookup, deterministic
  slicing from covering run ranges and incremental prefix/suffix acquisition.
  Repeated live lifecycle requests fetch only uncovered intervals instead of
  re-downloading the full 30d/180d/listing range. Research fetch failure keeps
  the independently acquired legacy production 15m/1h feeds as explicit
  fallbacks.
- Deterministic flattened `market_structure_memory_research.csv` export and
  version metadata. Batch export is sourced from each lifecycle's canonical
  initial snapshot and emits exactly one signal-time row per lifecycle, avoiding
  duplicate cohort counts and current-price/original-signal identity mixing.
  Coverage completeness/status, classification reasons, evidence status and
  absence interpretability are exportable. H-R5 has an explicit legacy-suppressed,
  HIGH/KEY_LEVEL historical R-to-S support indicator/count/distance surface.
- Deterministic Stage-36 validation artifacts are generated from canonical
  research lifecycles: `market_structure_validation.json`, macro coverage-state
  CSV, role cohort CSV and a separate frozen-hypothesis CSV. Coverage states are
  not treated as aliases for H-MS1–H-MS5: hypothesis eligibility is materialized
  independently as `ELIGIBLE`, `NOT_ELIGIBLE` or `UNAVAILABLE`, and unknown is
  never counted as false. They include explicit evaluated denominators for TP3/SL3
  first touch and 4h MFE/MAE. TP3/SL3 first-touch evaluation is sourced from the
  canonical Market Structure lifecycles and does not depend on optional Pareto
  flags. Ambiguous paths are excluded from the explicit decisive denominator.
  Assigned and unassigned macro/role populations and exact unassigned
  state/class counts are included in validation metadata.
  No threshold is optimized. Because the V0 text never defines the `DOWNSIDE`
  label operationally, that rate remains null with
  `UNAVAILABLE_DEFINITION_NOT_FROZEN` rather than being invented.

## Frozen production baseline

`fixtures/market_structure_production_baseline_v2.json` freezes six causal KOMA
lifecycles. Each digest covers:

- nearest and complete directional S/R selector sets;
- legacy active FVG and actionable imbalance selectors;
- TP1/TP2/TP3/TP5 raw obstruction count and first opposing level.
- engine, schema and projection identities paired with that decision surface.

Research ON/OFF parity is also tested directly. Setup type, scores, candidate
eligibility and the complete candidate payload are compared through the real
scanner assembly path. Decision Engine and TP/SL fields remain an immutable
production envelope when research data is attached.

The version cascade is also re-frozen in the existing post-entry compatibility
fixtures: Stage-0 semantic hash is
`302b8c2990eb688f1287f50547f4b92c3f1ef56d117fbadb95204e1e17445827`
and the Stage-2 current candidate fixture semantic hash is
`7296cd8544b559c9039de919215bd7f2925da31c54b895ca2a0e2a8693d4fb93`.
Their decision values are unchanged; the deltas are the approved Market
Structure version/config identities.

## Short replay smoke

Dataset: KOMAUSDT local 15m/1h validation history. With all five research
flags enabled, twenty causal lifecycle points were replayed.

- Production differences: `0`
- Future leakage: `0`
- Suppressed level observations retained: `38`
- Coverage state: `15 x MAPPED_LOCAL`,
  `5 x NO_LOCAL_LEVEL_BUT_MACRO_EXISTS`
- Legacy role observations: established `138`, failed `307`, fresh-unproven
  `234`, heavily-contested `38`, historical-new-role-confirmed `104`,
  historical-new-role-retested `16`, historical-new-role-unconfirmed `229`.
- Kernel stages: established `65`, failed `307`, fresh-unproven `234`,
  new-role-confirmed `168`, new-role-retested `24`, new-role-unconfirmed `268`.
- Role episode origins: continuation `172`, fresh-origin `177`, reclaim `261`,
  role-flip `456`; kernel-directional eligible observations: `316`.
- Historical Registry observations: `636` merged 1h levels, including `197`
  historical-only levels. Availability exclusions were zero on both sides in
  this replay.
- Macro reference observations: `820`; all `820` came from a
  prefix-incomplete but internally/suffix-complete source and are retained as
  positive-only evidence. These are per-lifecycle observations, not unique
  registry IDs across the replay.

One inspected old-level/new-role case had 55.25 hours of level lifetime versus
1.25 hours of current-role lifetime, 11/10 global touch/reaction observations,
10/7 historical touch/reaction observations before the role, but 0/0 after
the SUPPORT-to-RESISTANCE transition. The formation candle's overlap is not
miscounted as a later retest. Legacy directional eligibility was false while
the shadow class was `HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED` with LOW
confidence.

## Extended live-data smoke and manual A-E review

An additional non-frozen, read-only Binance smoke used KOMAUSDT from
2026-08-09 20:15 UTC through 2026-08-10 00:00 UTC. The acquisition contained
2,895 15m bars (declared 30-day recent window), 4,323 1h bars (180-day macro
window), and 3,645 4h bars (from the known listing grid candle). Sixteen
consecutive lifecycles were replayed causally with the research flags ON and
OFF.

- Production differences: `0`
- Future leakage: `0`
- Coverage states: `15 x MAPPED_LOCAL`,
  `1 x NO_LOCAL_LEVEL_BUT_MACRO_EXISTS`
- Suppressed level observations retained: `46`
- The macro re-entry example at 2026-08-09 21:45 UTC had recent TP3
  obstruction `0`, four qualified macro resistances in the TP3 corridor, and
  positive older price coverage.
- An old-level/new-role example had 44.25 hours of zone lifetime versus 3.5
  hours of current-role lifetime, 4/4 global touches/reactions, and 0/0
  post-role touches/reactions; it was classified
  `HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED`.
- A separate `FRESH_UNPROVEN` level was also observed.

That first live smoke established real extended-history acquisition and examples
A, D and E from Stage 32. A second targeted causal replay completed the missing
B/C review. The exact evidence and eight-candle 15m signal windows are frozen in
`fixtures/market_structure_manual_smoke_v1.json`.

- B — VELVETUSDT at 2026-08-13 03:00 UTC: local TP3 obstruction was zero with
  complete legacy-input evidence. The 30–180d corridor contained 19 traded bars
  across five distinct episodes, while complete 1h/4h macro search found no
  qualified reference. The state was `OLD_PRICE_COVERAGE_ONLY`.
- C — CAPUSDT at 2026-08-10 01:15 UTC: local TP3 obstruction was zero, entry was
  0.04433, the complete pre-signal observed high was 0.04433 and TP3 was
  0.0456599. Complete exhaustive listing history contained no qualified macro
  reference in the corridor. The state was `EDGE_OF_KNOWN_HISTORY`.

The signal OHLC windows and the extended evidence surfaces were inspected
together. Combined with the original KOMA observations, Stage-32 examples A-E
are now represented without synthetic classification inputs.

## Verification

- Dedicated memory/replay regression, export and dual-freeze suite: `92/92`
  passed.
- Main scanner suite: `307/307` passed.
- Market Structure engine package suite: `110/110` passed.
- Related feature-snapshot, target-aware, liquidity and Market Structure
  integration suite: `153/153` passed.
- Six causal lifecycles are re-frozen in the V2 production fixture; their
  hashes include engine/schema/projection identity as well as selector and
  target-aware outputs.
- S/R and FVG production mathematics remain unchanged; the engine/schema and
  projection version files identify the new audited baseline. Timestamp
  provenance remains built solely in the research package.
- Repeatable twenty-point short replay: zero production differences and zero
  future leakage observations; the exact cohort/evidence counts above are
  asserted by the dedicated suite.
- `MARKET_STRUCTURE_RESEARCH_V1_FREEZE_MANIFEST.json` pins every current
  component identity, the hypothesis/manual-smoke artifacts, V2 production
  hashes, the V2 exact replay golden and the rebaselined Stage-4 no-lookahead /
  determinism audit, plus the downstream Stage-0/Stage-2 compatibility
  fixtures by SHA-256. The original Release-A V0 manifest remains immutable
  and separately verified.

## Deliberate V0 boundaries

- Existing 15m recent S/R lookback is not enlarged; extended structural memory
  is 1h-only in this revision.
- Macro references never enter nearest directional selectors or obstruction
  counts.
- Macro FVG evidence remains explicitly disabled until its separate reliability
  definition is frozen.
- The frozen automated KOMA validation fixture covers only 14 days. The manual
  VELVET/CAP evidence validates the missing semantic B/C paths, but population
  of statistically useful 30–180 day outcome tables remains the next unseen
  backtest governed by the frozen hypotheses file.
- When listing time is unavailable, positive macro evidence may be retained from
  the longest available clean suffix, but absence stays censored and the run
  cannot claim exhaustive history or true price discovery.

## Next research run boundary

The deterministic short replay, extended live-data smoke, automated semantic
checks and Stage-32 A-E manual review pass. The Stage-36 artifact machinery is
ready, but statistically useful 30–180 day outcome populations are deliberately
not claimed before the next frozen unseen backtest.
