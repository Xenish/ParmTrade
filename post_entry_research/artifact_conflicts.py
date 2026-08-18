"""Fail closed on sync conflict copies and duplicate artifact representations."""
from __future__ import annotations

import re
from pathlib import Path

from artifact_catalog import SEALABLE_JSONL_PATHS, representation_conflicts


CRITICAL_RUN_ARTIFACT_FILENAMES = frozenset({
    "run_metadata.json",
    "progress.json",
    "backtest_summary.json",
    "lifecycle_history.json",
    "post_entry_api_quota_summary.json",
    "timeline.jsonl",
    "post_entry_tracker_state.json",
    "post_entry_collection_progress.json",
    "post_entry_collection_summary.json",
    "post_entry_feature_path.jsonl",
    "post_entry_market_structure_raw.jsonl",
    "post_entry_temporal_cache_manifest.json",
    "post_entry_prefetch_parity.json",
    "post_entry_funding_prefetch.jsonl",
    "post_entry_spot_prefetch.jsonl",
    "post_entry_derived_path.jsonl",
    "post_entry_derived_summary.json",
    "post_entry_future_labels.jsonl",
    "post_entry_future_labels_summary.json",
    *SEALABLE_JSONL_PATHS,
})


def _numbered_patterns(filename: str) -> tuple[re.Pattern, ...]:
    canonical = Path(filename)
    patterns = [re.compile(
        rf"^{re.escape(canonical.stem)} [1-9][0-9]*{re.escape(canonical.suffix)}$"
    )]
    if filename.endswith(".jsonl"):
        base = filename[:-len(".jsonl")]
        # Both common sync-provider placements are rejected.
        patterns.extend((
            re.compile(rf"^{re.escape(base)} [1-9][0-9]*\.jsonl\.zst$"),
            re.compile(rf"^{re.escape(filename)} [1-9][0-9]*\.zst$"),
        ))
    return tuple(patterns)


def find_numbered_conflict_copies(run_dir: str | Path) -> tuple[Path, ...]:
    root = Path(run_dir)
    if not root.is_dir():
        return ()
    conflicts: list[Path] = []
    for filename in CRITICAL_RUN_ARTIFACT_FILENAMES:
        canonical = Path(filename)
        patterns = _numbered_patterns(canonical.name)
        base = canonical.name.split(".")[0]
        parent = root / canonical.parent
        if not parent.is_dir():
            continue
        conflicts.extend(
            path for path in parent.glob(f"{base}*")
            if path.is_file() and any(pattern.fullmatch(path.name) for pattern in patterns)
        )
    return tuple(sorted(set(conflicts), key=lambda path: path.as_posix()))


def assert_no_numbered_conflict_copies(run_dir: str | Path) -> None:
    conflicts = find_numbered_conflict_copies(run_dir)
    if not conflicts:
        return
    names = ", ".join(path.name for path in conflicts)
    raise RuntimeError(
        "Run klasöründe senkronizasyon conflict artifact'leri bulundu; "
        f"canonical resume güvenli değil: {names}"
    )


def assert_no_artifact_representation_conflicts(run_dir: str | Path) -> None:
    conflicts = representation_conflicts(run_dir)
    if not conflicts:
        return
    names = ", ".join(f"{legacy} + {sealed}" for legacy, sealed in conflicts)
    raise RuntimeError(
        "Run klasöründe aynı logical artifact için legacy ve sealed "
        f"representation birlikte bulundu: {names}"
    )


def assert_no_artifact_conflicts(run_dir: str | Path) -> None:
    assert_no_numbered_conflict_copies(run_dir)
    assert_no_artifact_representation_conflicts(run_dir)
