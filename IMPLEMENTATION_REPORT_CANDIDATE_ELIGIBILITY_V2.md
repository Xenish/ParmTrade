# Candidate Eligibility V2 Implementation Report

## Final rule

Production candidate eligibility now requires all of the following:

```text
priceChange1hPct >= 1.5
AND atrPct1h >= 1.0
AND normalizedMove1h >= 1.0
AND existing RVOL gate
AND existing OI and legacy gates
```

The ATR percentage and normalized ATR move remain two independent conditions.

## Implementation points

- `main.py`: production constants, ATR short-circuit, rejection summary, filter/config metadata, model metadata, batch propagation and eligibility-version state migration.
- `post_entry_research/eligibility.py`: durable V2 gate contract and legacy V1 reader compatibility.
- `post_entry_research/collector.py`: V2 threshold propagation and timeline-reuse provenance.
- `post_entry_research/transitions.py`: `atrPctGateChanged` transition.
- `post_entry_research/derived.py`: current and frozen legacy transition validation.
- `candidate_variants.py`: 1.5 baseline, 2.0 shadow and read-only support for legacy 1.0 artifacts.
- `movement_viability.py` and `mfe_path.py`: active analyses use the V2 variant family, while frozen V1 artifacts resolve their own declared 1.0 baseline and shadow roles.
- `stage0_baseline.py`: current baseline fixture moved to V1.2 while V1.1 stays frozen.
- `post_entry_research/release.py`: release 1.1.0, synthetic acceptance contract 3.0 and an explicit production-decision-change manifest.

## State safety invariant

An active `candidate-prod-v1` lifecycle cannot supply `signalPrice` or `firstSeenAt` to a `candidate-prod-v2` lifecycle. Version mismatch closes the prior active record and lets the new production rule create a fresh lifecycle only at its first eligible timestamp.

## Compatibility policy

Historical V1 Stage 0/2/4 artifacts are retained. Readers accept their frozen schema where necessary, but all newly produced records use the V2 eligibility contract including `candidateEligibilityVersion` and `passesAtrPctGate`.
