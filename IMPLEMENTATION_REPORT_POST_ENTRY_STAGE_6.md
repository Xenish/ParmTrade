# ParmTrade — Post-Entry Stage 6 / Stage 6A Implementation Report
## Future Research Label Builder + Source-Schedule & Summary Integrity Hardening

## Result

Stage 6 remains a deterministic **offline future ground-truth layer**. Stage 6A closes three narrow contract gaps without changing default label math or frozen output bytes:

1. Stage-6 interval/tracked horizon are now bound to the Stage-4/5 source schedule; silent resampling is rejected.
2. Persisted Stage-6 summary is reconstructed from validated durable label rows and exact file hashes, then compared canonically/exactly.
3. `thresholds_pct` rejects NaN/±Inf/non-positive values in the config constructor.

No Stage 0–5 runtime module imports Stage 6. No market/API request is added.

## Stage-6 version / frozen default config

```text
POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION = 1.0
POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION = 1.0-research
intervalMinutes = 15
trackedHorizonMinutes = 240
horizonsMinutes = [15,30,60,120,240]
thresholdsPct = [1,2,3]
configHash = 481c6038e0397ac35c55122dbb436fba8dee8c51beb8a4bbb81862ad9677777a
```

Stage 6A is validator/config hardening only; schema/engine versions are intentionally unchanged.

## Stage 6A — source-schedule binding

New explicit error:

```text
PostEntryFutureLabelSourceScheduleMismatch
```

Current source contract is frozen by `DEFAULT_POST_ENTRY_CONFIG`:

```text
source interval = 15m
source tracked horizon = 240m
```

Before Stage-6 row build/record validation/sequence validation/pass execution/output load, Stage-6 requires:

```text
config.interval_minutes == DEFAULT_POST_ENTRY_CONFIG.interval_minutes
config.tracked_horizon_minutes == DEFAULT_POST_ENTRY_CONFIG.horizon_minutes
```

This prevents a Stage-6 config such as `interval_minutes=30` from consuming the existing 15m Stage-4 path while silently skipping T+15 bars. `interval_minutes` is therefore source metadata, not a resampling knob.

Hard-error tests cover:

```text
15m source + Stage6 30m interval
15m source + Stage6 60m interval
240m source + Stage6 480m tracked horizon
240m source + Stage6 120m tracked horizon
```

Default 15m/240m remains valid.

## Stage 6A — finite threshold config

`PostEntryFutureLabelConfig.__post_init__()` now requires every threshold to satisfy:

```text
math.isfinite(value)
and value > 0
```

Rejected at construction time:

```text
NaN
+Infinity
-Infinity
0
negative
```

This prevents late `allow_nan=False` config-hash failures.

## Stage 6A — durable summary reconstruction

`load_and_validate_stage6_outputs()` now performs:

1. Stage-4/5 source validation and identity/SHA binding.
2. Durable Stage-6 label row validation and source reconciliation.
3. Persisted summary shape/type/config/file-SHA validation.
4. Canonical `_future_label_summary(...)` reconstruction from the validated durable rows and exact current file hashes.
5. Canonical/exact persisted-summary equality check.

The following can no longer be mutated to another non-negative integer and pass validation:

```text
lifecycleCount
labelRowCount
fixedHorizonAvailability
remainingPathCompleteCount
remainingPathPartialCount
peakLabelCompleteCount
peakLabelPartialCount
troughLabelCompleteCount
troughLabelPartialCount
givebackLabelCompleteCount
givebackLabelPartialCount
apiRequestCount
```

The exact reconstruction also preserves the family invariant that complete + partial equals `labelRowCount` for remaining/peak/trough/giveback families.

## Unchanged Stage-6 math

Byte-identical versus approved Stage 6:

```text
post_entry_research/label_math.py
5381394cd242f953a045172687cbca8250e1d00813d2cd405237a6314bb64ab4
```

Unchanged semantics:

- future HIGH/LOW excursion math
- LONG/SHORT symmetry
- close-return math
- current-bar exclusion
- fixed 15/30/60/120/240 coverage
- remainingTrackedPath math
- threshold first-hit observation semantics
- peak/trough labels
- giveback labels
- Stage-5 causal-completeness propagation
- zero-API behavior

## Frozen output stability

Default valid Stage-6 output bytes are unchanged:

```text
post_entry_future_labels.jsonl
060e0ca7a0c26f171a85c71deb7931f993c914e25a9310372b12c8f7184d971d

post_entry_future_labels_summary.json
29fc2f53cc29dd5c66dfc2443a2257ebccff00dee38c0f015937a6288ffaf681
```

Frozen inputs remain:

```text
Stage4 post_entry_feature_path.jsonl
7e1ba8336d1ae0a8d104322998ad7f8250527b38e16341147f89a3f8932dad1c

Stage5 post_entry_derived_path.jsonl
c8c152a29f83faee4e5333a99c0998ab2dfd4a9addc7aaf616dca5e6e0cddcc4
```

Stage-0 semantic hash remains:

```text
dab74b13257417193539ae7ad296bbc3d0f25f2d9e8baffe701310c9f388843d
```

## Stage-6 label architecture retained

Artifacts:

```text
post_entry_future_labels.jsonl
post_entry_future_labels_summary.json
```

Label families remain:

- fixed 15/30/60/120/240m LONG/SHORT MFE/MAE and close return
- remaining tracked-path outcomes
- +1/+2/+3 LONG/SHORT first-hit observation primitives
- final peak/trough and additional running extrema
- future giveback/additional giveback risk
- explicit coverage and family quality

No `EXIT_NOW`, `SHORT_OPPORTUNITY`, `FLIP_NOW`, classifier, optimized threshold, or policy PnL target is introduced.

## Test results — Stage 6A source tree

```text
Stage6A hardening                   8 / 8 PASS
Stage6 targeted                  112 / 112 PASS
Stage0–6 targeted                403 / 403 PASS
Full unittest                    974 / 974 PASS
PYTHONPATH=. python -m pytest    1020 PASS + 542 subtests PASS
Python compile                   100 / 100 PASS
```

## Clean delivery packaging

The previous Stage-6 ZIP accidentally contained test-generated `historical_runs/*__run-*` files even though its report said otherwise. Stage 6A fixes the physical package.

Final delivery preparation removes:

```text
historical_runs/*__run-*
.pytest_cache
__pycache__
*.pyc
```

Retained non-suffixed historical fixture directories:

```text
historical_runs/2026-08-01T12-00-00Z
historical_runs/2026-08-02T11-30-00Z
```

Clean delivery set before `SHA256SUMS.txt` contains **245 files**. `SHA256SUMS.txt` is generated from those 245 physical files and does not include itself.

Clean staging was tested with test-generated run folders removed between long test gates:

```text
Stage0–6 targeted                403 / 403 PASS
Full unittest                    974 / 974 PASS
PYTHONPATH=. python -m pytest    1020 PASS + 542 subtests PASS
Python compile                   100 / 100 PASS
```

## Changed files for Stage 6A

Production/validation:

```text
post_entry_research/future_label_config.py
post_entry_research/future_labels.py
```

Tests:

```text
test_post_entry_stage6a_hardening.py
```

Documentation/reporting:

```text
CHANGELOG_POST_ENTRY_STAGE_6.md
IMPLEMENTATION_REPORT_POST_ENTRY_STAGE_6.md
TEST_REPORT_POST_ENTRY_STAGE_6.txt
docs/POST_ENTRY_06_Future_Research_Label_Builder.md
docs/POST_ENTRY_06A_Source_Schedule_Summary_Integrity_Hardening.md
```

## Runtime behavior changed?

**NO.** Legacy scanner, Stage-4 collector, Stage-5 running/phase math, MFE/MAE, TP/SL, MarketStructure and API/request behavior are unchanged. Stage 6A changes only Stage-6 config/source binding and persisted-output validation.

## Known limitation retained

Stage-4 data ends at original lifecycle T+240. A true 240-minute future window from every post-entry snapshot still requires a separate source extension to T+480; Stage 6/6A does not synthesize it.
