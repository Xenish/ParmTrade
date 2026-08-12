"""Minimal deterministic Stage-7 policy registry helpers."""
from __future__ import annotations

from typing import Iterable

from .models import ResearchPolicy, canonical_policy_config_hash


def validate_policy_registry(policies: Iterable[ResearchPolicy]) -> tuple[ResearchPolicy, ...]:
    result = tuple(policies)
    if not result:
        raise ValueError("En az bir policy gereklidir.")
    seen: dict[tuple[str, str], str] = {}
    for policy in result:
        policy_id = getattr(policy, "policy_id", None)
        version = getattr(policy, "policy_version", None)
        if not isinstance(policy_id, str) or not policy_id.strip():
            raise ValueError("policy_id non-empty str olmalıdır.")
        if not isinstance(version, str) or not version.strip():
            raise ValueError("policy_version non-empty str olmalıdır.")
        digest = canonical_policy_config_hash(policy)
        key = (policy_id, version)
        previous = seen.get(key)
        if previous is not None and previous != digest:
            raise ValueError("Aynı policyId/version farklı config ile registry'ye eklenemez.")
        if previous is not None:
            raise ValueError("Duplicate policyId/version/config registry'de yasak.")
        seen[key] = digest
    return result


__all__ = ["validate_policy_registry"]
