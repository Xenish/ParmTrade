# ParmTrade — Post-Entry Stage 6A
## Source-Schedule Binding & Summary Integrity Hardening

Stage 6A is a validator/config hardening revision. It does **not** change future excursion math, fixed-horizon semantics, threshold-hit math, peak/trough/giveback labels, LONG/SHORT symmetry, or the frozen Stage-6 output bytes for the default source.

## 1. Source schedule binding

Stage-6 `intervalMinutes` and `trackedHorizonMinutes` describe the Stage-4/5 source schedule; they are not resampling controls.

Current supported source contract:

```text
Stage-4/5 interval = 15m
Stage-4/5 tracked horizon = 240m
```

Before Stage-6 row build/validation or output load/run, `validate_future_label_source_schedule()` requires:

```text
config.interval_minutes == DEFAULT_POST_ENTRY_CONFIG.interval_minutes
config.tracked_horizon_minutes == DEFAULT_POST_ENTRY_CONFIG.horizon_minutes
```

Mismatch raises `PostEntryFutureLabelSourceScheduleMismatch`. This prevents a 30m Stage-6 config from silently skipping the T+15 source bar while consuming a 15m Stage-4 path.

Custom `horizons_minutes` remain allowed as label horizons when the source interval/horizon binding itself is 15m/240m.

## 2. Durable summary reconstruction

`load_and_validate_stage6_outputs()` now validates the persisted summary in two layers:

1. schema/types/config hash/file SHA binding;
2. reconstruct canonical summary directly from the already validated durable label rows and exact source/label file hashes.

Persisted summary must exactly equal the reconstructed summary.

This binds:

- lifecycleCount
- labelRowCount
- fixedHorizonAvailability
- remaining path complete/partial counts
- peak complete/partial counts
- trough complete/partial counts
- giveback complete/partial counts
- apiRequestCount
- feature/derived/label SHA fields

A counter can no longer be mutated to another non-negative integer and still pass validation.

## 3. Finite threshold config

`PostEntryFutureLabelConfig.__post_init__()` now requires every threshold to satisfy:

```text
math.isfinite(value)
and value > 0
```

NaN, +Infinity, -Infinity, zero, negative values, bools and non-numerics are rejected before config hashing/building.

## 4. Frozen output stability

The approved default Stage-6 frozen outputs remain byte-identical:

```text
post_entry_future_labels.jsonl
060e0ca7a0c26f171a85c71deb7931f993c914e25a9310372b12c8f7184d971d

post_entry_future_labels_summary.json
29fc2f53cc29dd5c66dfc2443a2257ebccff00dee38c0f015937a6288ffaf681
```

Therefore Stage-6 schema/engine versions remain `1.0` / `1.0-research`.

## 5. Unchanged math/runtime

Unchanged:

- `label_math.py`
- future excursion / close return
- current-bar exclusion
- fixed 15/30/60/120/240 coverage math
- remainingTrackedPath
- LONG/SHORT symmetry
- threshold hit observation semantics
- peak/trough/giveback label math
- Stage-4 and Stage-5 artifacts
- legacy scanner, MFE/MAE, TP/SL, MarketStructure

## 6. Packaging hygiene

Final Stage-6A delivery excludes test-generated:

```text
historical_runs/*__run-*
.pytest_cache
__pycache__
```

The two named non-suffixed historical fixture directories are retained. `SHA256SUMS.txt` is regenerated from the actual clean delivery set.
