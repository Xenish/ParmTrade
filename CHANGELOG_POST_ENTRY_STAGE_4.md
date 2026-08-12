# Changelog — Post-Entry Stage 4: Full Feature Path Collector

## v1.6 — Parallel Fetch Safety Hardening

### Fixed

- Spot acquisition içindeki `QuotaEmergencyError` artık `UNAVAILABLE` sonucuna
  dönüştürülmeden yükseltilir.
- Worker exception/HTTP 418/interrupt sonrasında ortak cooperative-cancellation token'ı
  aktif worker'ların yeni endpoint isteği başlatmasını engeller ve kök hatayı korur.
- İlk rollout profilleri `3/3/3/3` worker'a sabitlendi; worker `4` yalnız explicit CLI
  override ile açılır.
- Research-only quota/latency/safety özeti `post_entry_api_quota_summary.json` olarak
  persist edilir.
- Fallback MarketStructure history istekleri request-family sayaçlarında gerçek değeriyle
  raporlanır.

## v1.5 — Deterministic Different-Symbol Fetch Parallelism

### Added

- P0/P1/P2/P3 için başlangıçta `3/4/4/4` post-entry worker profili.
- `--post-entry-workers 1..4` operational CLI override ve runtime metadata.
- Aynı sembolde tek aktif fetch, monoton sequence commit ve `2 × worker` bounded ready buffer.
- Scanner telemetrisinden izole, canlı special-quota penceresiyle seed edilen fixed research limiter.
- Sequential/parallel byte parity, concurrency, failure, quota-emergency ve interrupt/resume regresyonları.

### Preserved

- Semantic post-entry config hash ve Stage 1–4 domain sözleşmeleri.
- Raw MS → feature → ACK → atomic tracker-state transaction sırası.
- Deterministik `analysisTimeMs → symbol → lifecycleId` artifact sırası.
- Scanner, Pareto ve production karar davranışları.
- Micro-reversal execution path.

## Added

- `post_entry_research/acquisition.py`
  - dependency-injected point-in-time observation provider
  - retryable / irrecoverable collection error separation
- `post_entry_research/artifacts.py`
  - deterministic JSONL feature/MS stores
  - idempotent append, identity conflict detection, corruption hard-fail
  - flush + fsync durable append
- `post_entry_research/collector.py`
  - timeline exact-time reuse
  - point-in-time collection orchestration
  - transaction order raw MS → feature → ACK → tracker save
  - crash/reconcile integrity checks
  - per-pass observation dedupe and tail processing
- `post_entry_research/market_structure_snapshot.py`
  - raw MS artifact record + deterministic ref
  - compact S/R/FVG projection
- `post_entry_research/eligibility.py`
  - `%1/%1.5/%2` membership
  - descriptive legacy scanner gate context
- `post_entry_research/collection_summary.py`
  - path completeness, source, request, artifact-size metrics
- Stage 4 example fixture with 17 snapshot lifecycle.
- 53 Stage-4 targeted tests.

## Changed

- `main.py`
  - historical batch gains a separate post-entry collection pass after legacy scan artifacts/metrics are finalized.
  - point-in-time research acquisition added without scanner eligibility gates.
  - MarketStructure can analyze already-acquired history so research does not refetch the same 15m/1h pair.
  - research requests run in isolated metrics/profile scope.
- `feature_snapshot.py`
  - future leakage guard is token-aware: `future*` result semantics are rejected while legitimate `futures*` fields are allowed.
- Pre-existing tests explicitly disable Stage 4 collection when their scope is legacy behavior only.

## Preserved

- Stage 0 semantic hash.
- Stage 1 schema/config/domain contract hashes.
- Stage 2 scanner parity fixture and output/request semantics.
- Stage 3 tracker fixture and tracker/scheduler state semantics.
- Legacy LONG scanner eligibility, WATCH/CONFIRMED, scoring, opportunityType, marketPhase behavior, MarketStructure V1.1 mathematics, candidate variants, MFE/MAE and TP/SL behavior.

## Known limitations

1. Timeline T0 rows do not contain the full raw 15m OHLCV in legacy artifacts. T0 reuse therefore stays PARTIAL instead of making an extra API request or fabricating values.
2. Historical funding helper does not currently expose an explicit normalized funding observation timestamp; existing cutoff semantics are preserved.
3. Point-fetch acquisition is stateless with respect to accepted lifecycle `marketPhase`; it records contemporaneous candidate context but does not reconstruct phase hysteresis.
4. Stage 4 intentionally contains no running MFE/MAE, deltas, future labels or policy logic.

## v1.1 / Stage 4A — Artifact & Semantic Hardening

### Fixed

- Persisted `features` are reconstructed as the Stage-2 core and revalidated when feature JSONL is loaded/written.
- Persisted snapshot identity is re-derived through Stage-1 lifecycle/snapshot builders.
- `latestClosed15mBar` now enforces positive finite OHLC, non-negative volume and valid high/low/open/close relationships.
- Raw MarketStructure artifact recursively rejects future pivot/zone/FVG event timestamps.
- Stateless `POINT_IN_TIME_FETCH` no longer emits fake `IGNITION / FIRST_COMPLETE_OBSERVATION`; market phase is explicitly deferred to Stage 5.
- Exact timeline matched rows use `LEGACY_MATCHED_RESULT` eligibility provenance, preventing false T0 OI rejection caused by non-persisted `oiSampleCount`.
- Top-level `missingFeatures` now unions Stage-2 core missing fields with Stage-4 artifact-level missing bar provenance.

### Preserved

- Legacy LONG eligibility and request ordering.
- WATCH / CONFIRMED and all score/classifier mathematics.
- Stage-1 identity/config contract.
- Stage-2 feature/scanner parity contract.
- Stage-3 tracker/scheduler/resume contract.
- MarketStructure V1.1 S/R/FVG mathematics.
- T0 no-extra-request timeline reuse policy.
- Tail replay, dedupe and artifact-before-ACK transaction ordering.

## v1.2 / Stage 4B — Cross-Contract Integrity Hardening

### Fixed

- Raw MarketStructure `status` is now restricted to `AVAILABLE`, `PARTIAL`, or `UNAVAILABLE`.
- Raw MarketStructure temporal validation now also covers pivot source time (`pivot_time_ms`) and FVG source-candle open times (`createdFromA/B/COpenTimeMs`).
- `latestClosed15mBar` and the Stage-2 feature core are now required to describe the same closed 15m candle: open/close times, OHLC, `analysisPrice`, and `currentPrice` cannot diverge.
- Timeline reuse uses legacy `analysisPrice` as the canonical `latestClose`, preventing stale/synthetic breakout-window closes from creating a second T0 price truth.
- Persisted `thresholdMembership` is re-derived from `features.priceChange1hPct` and must match exactly.
- Feature-row `marketStructureSummary` is now reconciled against the raw record referenced by `marketStructureRef`; a valid ref with a divergent compact summary is a hard integrity error.

### Preserved

- Stage 0 semantic baseline and Stage 1/2/3 frozen contracts.
- Legacy LONG scanner output/request behavior.
- MarketStructure V1.1 S/R/FVG mathematics.
- Stage 4 acquisition order, timeline reuse, point-fetch, tail replay, dedupe, crash/resume, and artifact-before-ACK transaction order.
- Stage 4 example fixture bytes/semantics remain valid; this revision hardens read/reconciliation boundaries rather than changing the frozen path data.

## v1.3 / Stage 4C — Eligibility & Chronology Integrity Hardening

### Fixed

- Persisted `scannerEligibilityAtTime` now has an exact key contract; unknown/extra fields are rejected.
- `eligibilityProvenance` is restricted to `LEGACY_MATCHED_RESULT` and `RECOMPUTED_FROM_FEATURE_CORE`.
- `passesCommonFilters` must equal the conjunction of price, RVOL, normalized-move and OI gates.
- Rejection-reason families are validated against the corresponding gate booleans; impossible true-gate/rejection combinations are rejected.
- `LEGACY_MATCHED_RESULT` requires all gates `true` and an empty rejection list.
- Raw MarketStructure chronology is validated in addition to future cutoffs: pivot source <= confirmation, zone first-confirmed <= last-updated, and FVG source candles A <= B <= C < availableAt.
- Raw MarketStructure `qualityReasons` is now `list[str]` only and `error` is `str | null` only.
- Standalone compact `marketStructureSummary` rows now enforce their full top-level/timeframe/compact-zone/compact-FVG shape instead of accepting a status-only object.

### Preserved

- Stage 0 semantic baseline and Stage 1/2/3 frozen contracts.
- Stage 4 example fixture bytes and 17-snapshot semantics.
- Legacy LONG scanner output/request behavior.
- MarketStructure V1.1 S/R/FVG mathematics.
- Timeline reuse, point-fetch acquisition order, tail replay, dedupe, crash/resume and artifact-before-ACK transaction ordering.



## v1.4 / Stage 4D — Frozen Fixture Validation & Semantic Parity Fix

### Fixed

- Regenerated the frozen T0 feature row through the current v1.3 timeline projection/feature-row builder so `latestClosed15mBar.close`, `features.latestClose`, `analysisPrice`, and `currentPrice` describe one canonical price truth.
- Updated the Stage-4 collection summary `artifactBytes.featurePath` to the current durable JSONL byte size.
- Bumped frozen example metadata to `post-entry-stage4-example-v1.2` and updated only the hashes of fixture files that actually changed.
- Expanded `test_realistic_stage4_example_fixture_is_frozen` from hash/count checks to row-level feature validation, raw MarketStructure validation, artifact-store reopen validation, T0 parity assertions, and feature↔raw MarketStructure reconciliation.

### Preserved

- Runtime collector/scanner files are byte-identical to Stage 4 v1.3.
- 17 snapshot lifecycle semantics, 1 timeline reuse + 16 point fetch, 16 raw MS records, and final 17/17 COMPLETED tracker state are unchanged.
- Stage 0 semantic baseline and Stage 1/2/3 frozen references are unchanged.
- Legacy LONG output/request behavior, MarketStructure V1.1 mathematics, tracker scheduling, tail replay, acquisition order and artifact-before-ACK semantics are unchanged.
