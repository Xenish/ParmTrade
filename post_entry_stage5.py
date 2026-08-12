"""Offline CLI for Stage-5 post-entry derived path generation."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from post_entry_phase_adapter import MainMarketPhaseReplayAdapter
from post_entry_research.derived import run_post_entry_derived_pass


def build_stage5_derived_artifacts(run_dir: str | Path, *, rebuild: bool = True):
    return run_post_entry_derived_pass(
        run_dir=run_dir,
        phase_adapter=MainMarketPhaseReplayAdapter(),
        rebuild=rebuild,
    )


def main_cli() -> int:
    parser = argparse.ArgumentParser(description="Build Stage-5 post-entry derived artifacts.")
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--no-rebuild", action="store_true")
    args = parser.parse_args()
    summary = build_stage5_derived_artifacts(args.run_dir, rebuild=not args.no_rebuild)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main_cli())
