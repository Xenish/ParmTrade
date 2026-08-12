"""Stage-0 semantic baseline helpers for the Post-Entry Research roadmap.

This module is intentionally outside the scanner decision path.  It provides a
small, deterministic contract for freezing current ParmTrade behaviour before
post-entry feature-path work begins.  Nothing here is imported by ``main.py``.

The baseline fixture is deliberately *semantic*: additive fields are allowed in
future stages, while changes to the frozen decision/outcome/research primitives
must be reviewed explicitly.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

STAGE0_BASELINE_VERSION = "post-entry-stage0-v1.2"
STAGE0_BASELINE_FIXTURE = "fixtures/post_entry_stage0_baseline_v1_2.json"
STAGE0_REQUIRED_SECTIONS = (
    "versions",
    "scanner",
    "lifecycle",
    "snapshotOutcome",
    "candidateVariants",
    "mfePath",
    "tpSl",
    "batchSummary",
)


class Stage0BaselineMismatch(AssertionError):
    """Raised when a frozen Stage-0 semantic value changes unexpectedly."""


def canonical_json(value: Any) -> str:
    """Return the canonical JSON representation used by the baseline hash."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def semantic_hash(value: Any) -> str:
    """SHA-256 over canonical JSON; dictionary insertion order is irrelevant."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def validate_stage0_payload(payload: Mapping[str, Any]) -> None:
    if not isinstance(payload, Mapping):
        raise TypeError("Stage-0 baseline payload mapping olmalıdır.")
    missing = [name for name in STAGE0_REQUIRED_SECTIONS if name not in payload]
    if missing:
        raise ValueError(f"Stage-0 baseline section eksik: {', '.join(missing)}")
    extra = sorted(set(payload) - set(STAGE0_REQUIRED_SECTIONS))
    if extra:
        raise ValueError(f"Stage-0 baseline beklenmeyen section: {', '.join(extra)}")


def build_stage0_fixture(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Build an immutable fixture object from an explicitly approved payload.

    The function does not write files.  Fixture replacement must therefore be a
    conscious source change rather than an automatic side effect of a test run.
    """
    validate_stage0_payload(payload)
    frozen = copy.deepcopy(dict(payload))
    return {
        "fixtureVersion": STAGE0_BASELINE_VERSION,
        "semanticHash": semantic_hash(frozen),
        "payload": frozen,
    }


def _diff(expected: Any, actual: Any, path: str = "$", *, limit: int = 40) -> list[str]:
    """Produce compact field-level differences for an actionable test failure."""
    differences: list[str] = []

    def walk(left: Any, right: Any, current: str) -> None:
        if len(differences) >= limit:
            return
        if isinstance(left, Mapping) and isinstance(right, Mapping):
            left_keys = set(left)
            right_keys = set(right)
            for key in sorted(left_keys - right_keys):
                differences.append(f"{current}.{key}: actual MISSING")
                if len(differences) >= limit:
                    return
            for key in sorted(right_keys - left_keys):
                differences.append(f"{current}.{key}: unexpected actual field")
                if len(differences) >= limit:
                    return
            for key in sorted(left_keys & right_keys):
                walk(left[key], right[key], f"{current}.{key}")
                if len(differences) >= limit:
                    return
            return
        if isinstance(left, list) and isinstance(right, list):
            if len(left) != len(right):
                differences.append(
                    f"{current}: list length expected={len(left)} actual={len(right)}"
                )
                return
            for index, (l_item, r_item) in enumerate(zip(left, right)):
                walk(l_item, r_item, f"{current}[{index}]")
                if len(differences) >= limit:
                    return
            return
        if left != right:
            differences.append(f"{current}: expected={left!r} actual={right!r}")

    walk(expected, actual, path)
    return differences


def verify_stage0_fixture(payload: Mapping[str, Any], fixture: Mapping[str, Any]) -> dict[str, Any]:
    """Verify payload against the frozen fixture and return hash metadata.

    A corrupted/stale fixture hash is rejected separately from a semantic code
    regression.  No file is ever rewritten by verification.
    """
    validate_stage0_payload(payload)
    if fixture.get("fixtureVersion") != STAGE0_BASELINE_VERSION:
        raise ValueError(
            "Stage-0 fixture version uyuşmuyor: "
            f"{fixture.get('fixtureVersion')!r} != {STAGE0_BASELINE_VERSION!r}"
        )
    expected = fixture.get("payload")
    if not isinstance(expected, Mapping):
        raise ValueError("Stage-0 fixture payload geçersiz.")
    validate_stage0_payload(expected)
    expected_hash = semantic_hash(expected)
    if fixture.get("semanticHash") != expected_hash:
        raise ValueError("Stage-0 fixture semanticHash payload ile uyuşmuyor.")

    actual = copy.deepcopy(dict(payload))
    actual_hash = semantic_hash(actual)
    if actual_hash != expected_hash:
        differences = _diff(expected, actual)
        suffix = "\n".join(f"  - {line}" for line in differences)
        raise Stage0BaselineMismatch(
            "Stage-0 semantic baseline değişti. Bu değişiklik onaylı değilse "
            "sonraki aşamaya geçmeyin.\n" + suffix
        )
    return {
        "fixtureVersion": STAGE0_BASELINE_VERSION,
        "semanticHash": actual_hash,
        "verified": True,
    }


def load_stage0_fixture(path: str | Path = STAGE0_BASELINE_FIXTURE) -> dict[str, Any]:
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8"))
