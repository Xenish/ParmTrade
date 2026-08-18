"""Decision-neutral role-lifecycle policy research primitives.

This package deliberately contains no production admission wiring.  Version 1 is
OBSERVE-only: callers can record the desired intervention and simulate its path,
but the effective production decision is always ``PASS_THROUGH``.
"""

from .policy import (
    CONSUMER_SCOPE,
    POLICY_MODE,
    POLICY_VERSION,
    DesiredDecision,
    EffectiveDecision,
    EvidenceGateStatus,
    PolicyConfigurationError,
    evaluate_role_policy,
    enforcement_hypothesis_id,
    stable_canary_bucket,
)
from .manifest import (
    ROLE_POLICY_OBSERVE_MANIFEST,
    ROLE_POLICY_OBSERVE_MANIFEST_HASH,
)
from .runtime import (
    ROLE_POLICY_OBSERVATION_SCHEMA_VERSION,
    ROLE_POLICY_EPISODE_SCHEMA_VERSION,
    ROLE_POLICY_OUTCOME_SCHEMA_VERSION,
    ROLE_POLICY_VALIDATION_SCHEMA_VERSION,
    ROLE_POLICY_MARKET_EPISODE_IDENTITY_VERSION,
    build_policy_validation_report,
    evaluate_live_policy_episodes,
    evaluate_policy_episodes,
    rebuild_policy_episodes,
    update_live_policy_episodes,
)
from .evidence_manifest import (
    ROLE_POLICY_EVIDENCE_MANIFEST,
    ROLE_POLICY_EVIDENCE_MANIFEST_HASH,
    ROLE_POLICY_EVIDENCE_MANIFEST_VERSION,
)

__all__ = [
    "CONSUMER_SCOPE",
    "POLICY_MODE",
    "POLICY_VERSION",
    "DesiredDecision",
    "EffectiveDecision",
    "EvidenceGateStatus",
    "PolicyConfigurationError",
    "evaluate_role_policy",
    "enforcement_hypothesis_id",
    "stable_canary_bucket",
    "ROLE_POLICY_OBSERVE_MANIFEST",
    "ROLE_POLICY_OBSERVE_MANIFEST_HASH",
    "ROLE_POLICY_OBSERVATION_SCHEMA_VERSION",
    "ROLE_POLICY_EPISODE_SCHEMA_VERSION",
    "ROLE_POLICY_OUTCOME_SCHEMA_VERSION",
    "ROLE_POLICY_VALIDATION_SCHEMA_VERSION",
    "ROLE_POLICY_MARKET_EPISODE_IDENTITY_VERSION",
    "build_policy_validation_report",
    "evaluate_live_policy_episodes",
    "evaluate_policy_episodes",
    "rebuild_policy_episodes",
    "update_live_policy_episodes",
    "ROLE_POLICY_EVIDENCE_MANIFEST",
    "ROLE_POLICY_EVIDENCE_MANIFEST_HASH",
    "ROLE_POLICY_EVIDENCE_MANIFEST_VERSION",
]
