"""Offline CLI for Stage-6 future research label generation."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from post_entry_research.future_labels import run_post_entry_future_label_pass


def build_stage6_future_labels(run_dir: str | Path, *, rebuild: bool = True):
    return run_post_entry_future_label_pass(run_dir=run_dir, rebuild=rebuild)


def main_cli() -> int:
    parser = argparse.ArgumentParser(description="Build Stage-6 post-entry future research labels.")
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--no-rebuild", action="store_true")
    args = parser.parse_args()
    summary = build_stage6_future_labels(args.run_dir, rebuild=not args.no_rebuild)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main_cli())
