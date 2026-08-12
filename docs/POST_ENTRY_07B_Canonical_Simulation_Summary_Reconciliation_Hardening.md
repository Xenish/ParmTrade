# Post-Entry Stage 7B — Canonical Simulation Summary Reconciliation

Stage 7 durable simulations are now reconciled against the immutable Stage-4 source and their durable event logs on every load. The replay does not execute a policy again and does not consult Stage 6.

It canonically verifies entry/exit state, raw exit semantics, ambiguity and exclusion flags, gross/net return, execution costs, position fractions, event/decision counts, evaluation anchor and LONG/(optional) SHORT leg summaries. A Stage-7 policy dataset consumer must pass this reconciliation through `load_and_validate_policy_simulation_outputs` before ingesting results.

Frozen valid event, simulation and evaluation output bytes are not rewritten by Stage 7B.
