"""Pure OBSERVE-only role-policy decision contract.

The distinction between desired and effective decisions is a safety boundary.
Evidence may describe a future intervention, but this module cannot enforce it.
"""

from __future__ import annotations

from enum import Enum
import hashlib
from typing import Any, Mapping


POLICY_VERSION = "role-lifecycle-policy-observe-v1.1"
POLICY_MODE = "OBSERVE"
CONSUMER_SCOPE = "LONG_ENTRY"


class DesiredDecision(str, Enum):
    PASS = "PASS"
    FORCE_WATCH = "FORCE_WATCH"
    REJECT = "REJECT"
    OBSERVE_ONLY = "OBSERVE_ONLY"


class EffectiveDecision(str, Enum):
    PASS_THROUGH = "PASS_THROUGH"


class EvidenceGateStatus(str, Enum):
    NOT_REQUIRED = "NOT_REQUIRED"
    NOT_PASSED = "NOT_PASSED"
    PASSED = "PASSED"
    FAILED = "FAILED"


class PolicyConfigurationError(ValueError):
    """Raised when a caller attempts to use the OBSERVE package to enforce."""


_PASS_STAGES = frozenset(
    {
        "NEW_ROLE_RETESTED",
        "HISTORICAL_LEVEL_NEW_ROLE_RETESTED",
        "NEW_ROLE_CONFIRMED",
        "HISTORICAL_LEVEL_NEW_ROLE_CONFIRMED",
        "ESTABLISHED",
        "ESTABLISHED_CURRENT_ROLE",
    }
)
_WATCH_STAGES = frozenset(
    {
        "FRESH_UNPROVEN",
        "NEW_ROLE_UNCONFIRMED",
        "HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED",
    }
)
_REJECT_STAGES = frozenset({"FAILED", "FAILED_CURRENT_ROLE"})


def enforcement_hypothesis_id(
    role_lifecycle_stage: str | None,
    desired: DesiredDecision,
) -> str | None:
    stage = str(role_lifecycle_stage or "").upper()
    if desired is DesiredDecision.FORCE_WATCH and stage in {
        "FRESH_UNPROVEN", "NEW_ROLE_UNCONFIRMED",
        "HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED",
    }:
        normalized = (
            "NEW_ROLE_UNCONFIRMED"
            if "NEW_ROLE_UNCONFIRMED" in stage else "FRESH_UNPROVEN"
        )
        return f"{normalized}_FORCE_WATCH"
    if desired is DesiredDecision.REJECT and stage in {
        "FAILED", "FAILED_CURRENT_ROLE"
    }:
        return "FAILED_CURRENT_ROLE_REJECT"
    return None


def desired_decision_for(
    role_lifecycle_stage: str | None,
    contestation_state: str | None = None,
) -> DesiredDecision:
    """Map orthogonal lifecycle state to a research intervention.

    Heavy contestation is never interpreted as invalidation.  It therefore
    suppresses all intervention hypotheses, including a coincident FAILED stage,
    and remains OBSERVE_ONLY until independently validated.
    """

    if str(contestation_state or "NORMAL").upper() == "HEAVILY_CONTESTED":
        return DesiredDecision.OBSERVE_ONLY
    stage = str(role_lifecycle_stage or "").upper()
    if stage in _PASS_STAGES:
        return DesiredDecision.PASS
    if stage in _WATCH_STAGES:
        return DesiredDecision.FORCE_WATCH
    if stage in _REJECT_STAGES:
        return DesiredDecision.REJECT
    return DesiredDecision.OBSERVE_ONLY


def _gate_for(
    desired: DesiredDecision,
    evidence_gates: Mapping[str, Mapping[str, Any]] | None,
    *, hypothesis_id: str | None = None,
) -> tuple[EvidenceGateStatus, str | None]:
    if desired in {DesiredDecision.PASS, DesiredDecision.OBSERVE_ONLY}:
        return EvidenceGateStatus.NOT_REQUIRED, None
    gates = evidence_gates or {}
    raw = gates.get(hypothesis_id, {}) if hypothesis_id else {}
    try:
        status = EvidenceGateStatus(str(raw.get("status", "NOT_PASSED")))
    except ValueError:
        status = EvidenceGateStatus.NOT_PASSED
    version = raw.get("version")
    return status, None if version is None else str(version)


def evaluate_role_policy(
    *,
    role_lifecycle_stage: str | None,
    contestation_state: str | None = "NORMAL",
    evidence_gates: Mapping[str, Mapping[str, Any]] | None = None,
    mode: str = POLICY_MODE,
    policy_version: str = POLICY_VERSION,
) -> dict[str, Any]:
    """Evaluate one scanner observation without mutating its raw status.

    ``mode`` is intentionally rejected unless it is exactly OBSERVE.  Even a
    PASSED evidence record cannot change ``effectiveDecision`` in this release.
    The desired decision remains available to the policy-path simulator.
    """

    if str(mode).upper() != POLICY_MODE:
        raise PolicyConfigurationError(
            f"{POLICY_VERSION} cannot enable ENFORCE"
        )
    desired = desired_decision_for(role_lifecycle_stage, contestation_state)
    hypothesis_id = enforcement_hypothesis_id(
        role_lifecycle_stage, desired
    )
    gate_status, gate_version = _gate_for(
        desired, evidence_gates, hypothesis_id=hypothesis_id
    )
    effective = EffectiveDecision.PASS_THROUGH
    result = {
        "policyVersion": str(policy_version),
        "policyMode": POLICY_MODE,
        "consumerScope": CONSUMER_SCOPE,
        "roleLifecycleStage": role_lifecycle_stage,
        "contestationState": contestation_state or "NORMAL",
        "desiredDecision": desired.value,
        "evidenceGateHypothesisId": hypothesis_id,
        "evidenceGateStatus": gate_status.value,
        "evidenceGateVersion": gate_version,
        "effectiveDecision": effective.value,
        "policyStatusCap": None,
    }
    # Keep this assertion adjacent to serialization.  It guards future edits as
    # well as malformed gate configuration supplied by a caller.
    if result["evidenceGateStatus"] != EvidenceGateStatus.PASSED.value:
        assert result["effectiveDecision"] == EffectiveDecision.PASS_THROUGH.value
    assert result["effectiveDecision"] == EffectiveDecision.PASS_THROUGH.value
    return result


def stable_canary_bucket(rollout_salt_version: str, symbol: str) -> int:
    """Return the cross-runtime stable symbol cohort bucket in ``[0, 99]``.

    The policy version must not be passed here: changing action maps must not
    reshuffle longitudinal canary cohorts.  The algorithm is frozen as the first
    eight SHA-256 digest bytes interpreted as an unsigned big-endian integer.
    """

    if not rollout_salt_version or not symbol:
        raise ValueError("rollout_salt_version and symbol are required")
    payload = f"{rollout_salt_version}:{symbol}".encode("utf-8")
    digest = hashlib.sha256(payload).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=False) % 100
