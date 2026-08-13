"""Authoritative additive consumer views over canonical scanner candidates.

The view contract intentionally stores references instead of duplicating full
candidate rows.  ``resultIndex`` addresses the sibling canonical ``results``
collection and ``candidateObservationId`` verifies the referenced identity.
PROD-4 may change only LONG membership; raw and reverse-short membership always
contain the complete canonical source universe.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

from .canonical import candidate_observation_id


LONG_ENTRY_VIEWS_VERSION = "long-entry-views-v1.0.0"


def _deep_freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({
            key: _deep_freeze(item) for key, item in value.items()
        })
    if isinstance(value, list):
        return tuple(_deep_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return copy.deepcopy(value)


_LONG_ENTRY_VIEWS_MANIFEST_MUTABLE = {
    "contractVersion": LONG_ENTRY_VIEWS_VERSION,
    "contractType": "ADDITIVE_CANONICAL_CANDIDATE_REFERENCE_VIEWS",
    "sourceCollection": "SIBLING_CANONICAL_RESULTS",
    "referenceContract": {
        "primary": "resultIndex",
        "identityCheck": "candidateObservationId",
        "ordering": "CANONICAL_SOURCE_ORDER",
        "fullCandidateRowsDuplicated": False,
    },
    "views": {
        "rawCandidates": "ALL_CANONICAL_CANDIDATES",
        "longEntryResults": (
            "LONG_ELIGIBILITY_TRUE_OR_LEGACY_CONTRACT_ABSENT_PASS_THROUGH"
        ),
        "longSuppressedResults": "LONG_ELIGIBILITY_EXPLICIT_FALSE",
        "reverseShortSourceResults": "ALL_CANONICAL_CANDIDATES",
    },
    "consumerIsolation": {
        "prod4Scope": "LONG_ENTRY_ONLY",
        "rolePolicyMode": "OBSERVE_ONLY_NOT_ENFORCED",
        "rolePolicyAffectsLongView": False,
        "longSuppressionDeletesCanonicalCandidate": False,
        "longSuppressionAffectsReverseShortSource": False,
        "longSuppressionAffectsPostEntryTracking": False,
    },
}

LONG_ENTRY_VIEWS_MANIFEST = _deep_freeze(
    _LONG_ENTRY_VIEWS_MANIFEST_MUTABLE
)
LONG_ENTRY_VIEWS_MANIFEST_HASH = hashlib.sha256(
    json.dumps(
        _LONG_ENTRY_VIEWS_MANIFEST_MUTABLE,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
).hexdigest()


def get_long_entry_views_manifest() -> dict[str, Any]:
    """Return a detached JSON-compatible copy of the frozen view manifest."""

    return _thaw(LONG_ENTRY_VIEWS_MANIFEST)


def _long_eligible(candidate: Mapping[str, Any]) -> bool:
    eligibility = candidate.get("longEligibility")
    if not isinstance(eligibility, Mapping):
        # Old durable observations predate PROD-4.  Preserve their historical
        # pass-through behavior instead of silently suppressing them.
        return True
    return eligibility.get("eligible") is True


def _reference(candidate: Mapping[str, Any], result_index: int) -> dict[str, Any]:
    return {
        "resultIndex": result_index,
        "candidateObservationId": candidate_observation_id(candidate),
        "symbol": candidate.get("symbol"),
    }


def _view(references: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    detached = [copy.deepcopy(dict(item)) for item in references]
    return {
        "count": len(detached),
        "references": detached,
    }


def build_long_entry_views(
    candidates: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Build deterministic, non-mutating consumer views.

    Role-policy fields are intentionally ignored because that policy remains in
    OBSERVE.  At this release, only frozen PROD-4 ``longEligibility`` controls
    the LONG-entry view.
    """

    if isinstance(candidates, (str, bytes)) or not isinstance(
        candidates, Sequence
    ):
        raise TypeError("candidates must be a sequence of mappings")

    raw: list[dict[str, Any]] = []
    long_entry: list[dict[str, Any]] = []
    long_suppressed: list[dict[str, Any]] = []
    for index, candidate in enumerate(candidates):
        if not isinstance(candidate, Mapping):
            raise TypeError(f"candidate at index {index} must be a mapping")
        reference = _reference(candidate, index)
        raw.append(reference)
        if _long_eligible(candidate):
            long_entry.append(reference)
        else:
            long_suppressed.append(reference)

    return {
        "contractVersion": LONG_ENTRY_VIEWS_VERSION,
        "manifestHash": LONG_ENTRY_VIEWS_MANIFEST_HASH,
        "sourceCollection": "SIBLING_CANONICAL_RESULTS",
        "referenceContract": {
            "primary": "resultIndex",
            "identityCheck": "candidateObservationId",
        },
        "longEntryPolicyBasis": "PROD4_LONG_ELIGIBILITY_ONLY",
        "rolePolicyEnforced": False,
        "rawCandidates": _view(raw),
        "longEntryResults": _view(long_entry),
        "longSuppressedResults": _view(long_suppressed),
        "reverseShortSourceResults": _view(raw),
    }


def referenced_result_indexes(
    views: Mapping[str, Any], view_name: str,
) -> tuple[int, ...]:
    """Resolve a named view to immutable sibling-result indexes."""

    view = views.get(view_name)
    if not isinstance(view, Mapping):
        raise KeyError(view_name)
    references = view.get("references")
    if isinstance(references, (str, bytes)) or not isinstance(
        references, Sequence
    ):
        raise ValueError(f"invalid references for {view_name}")
    indexes = []
    for reference in references:
        if not isinstance(reference, Mapping):
            raise ValueError(f"invalid reference for {view_name}")
        index = reference.get("resultIndex")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ValueError(f"invalid resultIndex for {view_name}")
        indexes.append(index)
    return tuple(indexes)
