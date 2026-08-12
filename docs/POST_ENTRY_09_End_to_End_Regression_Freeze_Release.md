# Post-Entry Stage 9 — End-to-End Freeze & Release

Stage 9 is an `INFRASTRUCTURE_FREEZE`, not a trading-rule promotion. It consumes frozen Stage 4–8 artifacts offline, validates the Stage 4→7B dependency chain, runs a deterministic Stage-8 smoke test, audits future leakage, and creates a release manifest plus hash lock.

Use the canonical fixture and release runner:

```bash
python3 post_entry_stage9.py \
  --fixture fixtures/post_entry_stage9_e2e_v1 \
  --prepare-fixture \
  --release-dir releases/post_entry_research_v1_0_0 \
  --zip releases/post_entry_research_v1_0_0.zip
```

The release remains `RESEARCH_ONLY`: `legacyLongProductionBehaviorChanged=false` and `productionDecisionChanges=[]`. The manifest records known limitations such as 15-minute intrabar ambiguity, incomplete future horizons, zero-cost/funding assumptions, and the distinction between research association and production edge.
