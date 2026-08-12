"""Lifecycle-level, purged chronological Stage-8 split planning."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .config import DEFAULT_EMBARGO_MINUTES, stable_hash

MINUTE_MS = 60_000
SPLIT_ROLES = ("DEV", "VALIDATION", "HOLDOUT", "PURGED")


@dataclass(frozen=True, slots=True)
class SplitSpec:
    dev_end_time_ms: int
    validation_end_time_ms: int
    holdout_end_time_ms: int | None = None
    embargo_minutes: int = DEFAULT_EMBARGO_MINUTES
    timezone: str = "UTC"
    assignment_rule_version: str = "PURGED_CHRONOLOGICAL_LIFECYCLE_V1"

    def __post_init__(self) -> None:
        values = (self.dev_end_time_ms, self.validation_end_time_ms)
        if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in values):
            raise ValueError("Split boundaries positive int ms olmalıdır.")
        if self.validation_end_time_ms <= self.dev_end_time_ms:
            raise ValueError("validation boundary DEV boundary sonrası olmalıdır.")
        if self.holdout_end_time_ms is not None and self.holdout_end_time_ms <= self.validation_end_time_ms:
            raise ValueError("holdout end validation boundary sonrası olmalıdır.")
        if self.embargo_minutes != DEFAULT_EMBARGO_MINUTES:
            raise ValueError("Stage8 primary split future-information footprint tam 240 dakika olmalıdır.")
        if self.timezone != "UTC":
            raise ValueError("Stage8 primary split timezone UTC olmalıdır.")

    def to_dict(self) -> dict[str, object]:
        return {
            "timezone": self.timezone, "devEndTimeMs": self.dev_end_time_ms,
            "validationEndTimeMs": self.validation_end_time_ms,
            "holdoutEndTimeMs": self.holdout_end_time_ms,
            "embargoMinutes": self.embargo_minutes,
            "assignmentRuleVersion": self.assignment_rule_version,
            "splitMode": "PURGED_CHRONOLOGICAL_LIFECYCLE",
        }


def create_split_manifest(lifecycle_rows: Sequence[Mapping[str, Any]], spec: SplitSpec | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(spec, Mapping):
        if spec.get("splitMode") == "RANDOM_SNAPSHOT":
            raise ValueError("Stage8 RANDOM_SNAPSHOT split kesinlikle yasaktır.")
        spec = SplitSpec(
            dev_end_time_ms=spec["devEndTimeMs"], validation_end_time_ms=spec["validationEndTimeMs"],
            holdout_end_time_ms=spec.get("holdoutEndTimeMs"), embargo_minutes=spec.get("embargoMinutes", DEFAULT_EMBARGO_MINUTES),
        )
    if not isinstance(spec, SplitSpec):
        raise TypeError("SplitSpec veya mapping gerekir.")
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in lifecycle_rows:
        lifecycle_id = str(row["lifecycleId"])
        grouped[lifecycle_id].append(row)
    assignments: list[dict[str, Any]] = []
    horizon_ms = spec.embargo_minutes * MINUTE_MS
    for lifecycle_id, copies in sorted(grouped.items()):
        if len(copies) != 1:
            raise ValueError("Stage8 lifecycle dataset duplicate lifecycleId içeremez.")
        row = copies[0]
        start = int(row["entryTimeMs"]); end = start + horizon_ms
        if start < spec.dev_end_time_ms:
            role = "DEV" if end <= spec.dev_end_time_ms else "PURGED"
        elif start < spec.validation_end_time_ms:
            role = "VALIDATION" if end <= spec.validation_end_time_ms else "PURGED"
        elif spec.holdout_end_time_ms is None:
            role = "HOLDOUT"
        elif start < spec.holdout_end_time_ms:
            role = "HOLDOUT" if end <= spec.holdout_end_time_ms else "PURGED"
        else:
            role = "PURGED"
        assignments.append({
            "lifecycleId": lifecycle_id, "symbol": row["symbol"], "entryTimeMs": start,
            "informationFootprintStartMs": start, "informationFootprintEndMs": end, "splitRole": role,
            "snapshotCount": int(row["snapshotCount"]),
        })
    _validate_assignments(assignments)
    by_role = {role: [row for row in assignments if row["splitRole"] == role] for role in SPLIT_ROLES}
    symbols = {role: sorted({str(row["symbol"]) for row in rows}) for role, rows in by_role.items()}
    non_purged = {role: set(symbols[role]) for role in ("DEV", "VALIDATION", "HOLDOUT")}
    manifest = {
        "splitSpec": spec.to_dict(), "splitSpecHash": stable_hash(spec.to_dict()), "assignments": assignments,
        "counts": {role: {"lifecycleCount": len(rows), "snapshotCount": sum(r["snapshotCount"] for r in rows), "symbolCount": len(symbols[role])} for role, rows in by_role.items()},
        "symbolsBySplit": symbols,
        "symbolOverlapCount": len((non_purged["DEV"] & non_purged["VALIDATION"]) | (non_purged["DEV"] & non_purged["HOLDOUT"]) | (non_purged["VALIDATION"] & non_purged["HOLDOUT"])),
        "leakageAudit": {"lifecycleOverlapCount": 0, "footprintBoundaryViolations": 0},
    }
    manifest["splitHash"] = stable_hash(manifest)
    return manifest


def _validate_assignments(assignments: Sequence[Mapping[str, Any]]) -> None:
    by_id: dict[str, str] = {}
    for assignment in assignments:
        lifecycle_id, role = str(assignment["lifecycleId"]), assignment["splitRole"]
        if role not in SPLIT_ROLES:
            raise ValueError("Geçersiz split role.")
        previous = by_id.setdefault(lifecycle_id, role)
        if previous != role:
            raise ValueError("Aynı lifecycle birden çok Stage8 split'te olamaz.")


def validate_split_manifest(lifecycle_rows: Sequence[Mapping[str, Any]], manifest: Mapping[str, Any]) -> None:
    """Reject a persisted assignment/count/hash changed without recomputing its split."""
    required = {"splitSpec", "splitSpecHash", "assignments", "counts", "symbolsBySplit", "symbolOverlapCount", "leakageAudit", "splitHash"}
    if set(manifest) != required:
        raise ValueError("Stage8 split manifest exact schema uyuşmuyor.")
    spec_payload = manifest["splitSpec"]
    if manifest["splitSpecHash"] != stable_hash(spec_payload):
        raise ValueError("Stage8 split specHash canonical payload ile uyuşmuyor.")
    expected = create_split_manifest(lifecycle_rows, spec_payload)
    if stable_hash({key: manifest[key] for key in manifest if key != "splitHash"}) != manifest["splitHash"]:
        raise ValueError("Stage8 splitHash canonical manifest ile uyuşmuyor.")
    if expected != dict(manifest):
        raise ValueError("Stage8 split manifest lifecycle source + spec canonical rebuild ile uyuşmuyor.")


def rows_for_split(snapshot_rows: Sequence[Mapping[str, Any]], manifest: Mapping[str, Any], role: str) -> list[Mapping[str, Any]]:
    if role not in SPLIT_ROLES:
        raise ValueError("Geçersiz split role.")
    by_id = {str(item["lifecycleId"]): item["splitRole"] for item in manifest["assignments"]}
    return [row for row in snapshot_rows if by_id.get(str(row["identity"]["lifecycleId"])) == role]
