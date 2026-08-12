"""Durable Stage-7 policy simulation/evaluation artifacts."""
from __future__ import annotations

from pathlib import Path

from ..artifacts import _JsonlIdentityStore
from ..derived_artifacts import sha256_file, write_json_atomic

POLICY_EVENTS_FILENAME = "post_entry_policy_events.jsonl"
POLICY_SIMULATIONS_FILENAME = "post_entry_policy_simulations.jsonl"
POLICY_EVALUATIONS_FILENAME = "post_entry_policy_evaluations.jsonl"
POLICY_SUMMARY_FILENAME = "post_entry_policy_summary.json"


class PolicyEventArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path, *, validator=None) -> None:
        super().__init__(path, key_field="eventId", validator=validator)


class PolicySimulationArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path, *, validator=None) -> None:
        super().__init__(path, key_field="simulationId", validator=validator)


class PolicyEvaluationArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path, *, validator=None) -> None:
        super().__init__(path, key_field="simulationId", validator=validator)


__all__ = [
    "POLICY_EVENTS_FILENAME", "POLICY_SIMULATIONS_FILENAME",
    "POLICY_EVALUATIONS_FILENAME", "POLICY_SUMMARY_FILENAME",
    "PolicyEventArtifactStore", "PolicySimulationArtifactStore",
    "PolicyEvaluationArtifactStore", "sha256_file", "write_json_atomic",
]
