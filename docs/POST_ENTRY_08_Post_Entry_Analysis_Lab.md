# Post-Entry Stage 8 — Analysis Lab

`post_entry_research.analysis_lab` is an offline research package. It reads and validates durable Stage 4, 5 and 6 artifacts; it never calls a market API and is not in the `main.py` execution path.

The lab maintains separate snapshot, lifecycle and (Stage-7B-gated) policy datasets. Features must come from the explicit causal feature registry; Stage-6 labels and Stage-7 evaluations cannot enter the feature matrix. Splits are lifecycle-level chronological splits with a default 240-minute information-footprint embargo. Snapshot-random splits are rejected.

Use the CLI through `python -m post_entry_research.analysis_lab.cli`. Core commands are `build-dataset`, `register-hypothesis`, `freeze-hypothesis`, `run-experiment`, and `run-holdout`. Exploratory hypotheses run on DEV only; holdout accepts only a frozen confirmatory specification and appends to `analysis_holdout_access_ledger.jsonl` in the separate analysis run directory.
