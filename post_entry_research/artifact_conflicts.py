"""Fail closed when sync providers create numbered artifact conflict copies."""
from __future__ import annotations

import re
from pathlib import Path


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
})


def find_numbered_conflict_copies(run_dir: str | Path) -> tuple[Path, ...]:
    root = Path(run_dir)
    if not root.is_dir():
        return ()
    conflicts: list[Path] = []
    for filename in CRITICAL_RUN_ARTIFACT_FILENAMES:
        canonical = Path(filename)
        pattern = re.compile(
            rf"^{re.escape(canonical.stem)} [1-9][0-9]*{re.escape(canonical.suffix)}$"
        )
        conflicts.extend(
            path for path in root.glob(f"{canonical.stem} *{canonical.suffix}")
            if path.is_file() and pattern.fullmatch(path.name)
        )
    return tuple(sorted(set(conflicts), key=lambda path: path.name))


def assert_no_numbered_conflict_copies(run_dir: str | Path) -> None:
    conflicts = find_numbered_conflict_copies(run_dir)
    if not conflicts:
        return
    names = ", ".join(path.name for path in conflicts)
    raise RuntimeError(
        "Run klasöründe senkronizasyon conflict artifact'leri bulundu; "
        f"canonical resume güvenli değil: {names}"
    )
