# Genesis V1 / Fresh SR V1 Research Handoff

## Genesis V1 canonical state contract

`GENESIS_V1` applies final states in this exact priority order:

1. `WEAK_MARKET_GENESIS`: `marketClass == WEAK_MARKET`
2. `FRONT_LOADED_DECEL`: `phaseClass == DECELERATING`
3. `HIGH_OVEREXTENDED`: `impulseClass == HIGH` and recovery is `OVEREXTENDED`
4. `HIGH_CLEAN_BUILD`: `impulseClass == HIGH`, recovery is `MID`, and
   participation is `BROAD_BUILD` or `BUILD_BIASED`
5. `UNDERDEVELOPED_BUILD`: `impulseClass == NORMAL`, phase is `ACCELERATING`,
   recovery is `LOW` or `MID`, and participation is `BROAD_BUILD` or
   `BUILD_BIASED`
6. `MIXED_OTHER`: fallback

The 588-row historical golden is generated from
`fixtures/genesis_v1_causal_inputs.json` by the standalone
`genesis_reference_oracle.py`. The oracle does not import the production
classifier. `rebuild_genesis_v1_fixture.py` deterministically rebuilds the
expected-output fixture.

## Persisted Fresh SR V1 three-state contract

Persisted `FRESH_SR_V1` telemetry and downstream research cohorts are separate
contracts. The persisted field retains these meanings:

- `freshGeometry is True`: Fresh geometry passed.
- `freshGeometry is False`: a valid pivot was evaluated and geometry failed.
- `freshGeometry is None` with
  `freshRecoveryMissingReason == SEARCH_FRESH_PIVOT_NOT_FOUND`: no qualifying
  pivot was found; data quality is `UNAVAILABLE` under the frozen V1 contract.
- `freshGeometry is None` with another explicit missing reason: the observation
  could not be evaluated because required input was unavailable or invalid.

No-pivot observations must not be rewritten as persisted `False/COMPLETE`.

## Analysis-only cohort choices

Before opening OOS outcomes, each hypothesis must freeze its denominator. Two
valid examples are:

- `Fresh` versus `ValidNoFresh`
- `Fresh` versus `ValidNoFresh + NoPivot`

Suggested analysis-only predicates:

```python
is_fresh = freshGeometry is True
is_valid_nofresh = freshGeometry is False
is_no_pivot = (
    freshGeometry is None
    and freshRecoveryMissingReason == "SEARCH_FRESH_PIVOT_NOT_FOUND"
)
is_true_data_missing = (
    freshGeometry is None
    and freshRecoveryMissingReason != "SEARCH_FRESH_PIVOT_NOT_FOUND"
)
```

These cohorts do not change persisted `FRESH_SR_V1`, production eligibility, or
execution behavior. Exploratory hypothesis output must not be inspected before
the pre-registered validation verdict is produced for an untouched dataset.
