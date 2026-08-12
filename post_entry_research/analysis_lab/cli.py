"""Small explicit CLI for the offline Stage-8 workflow."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .artifacts import initialize_analysis_run, write_hypothesis, write_result
from .config import AnalysisConfig, stable_hash
from .dataset import build_lifecycle_dataset, build_snapshot_research_dataset
from .experiments import execute_holdout, run_experiment
from .hypothesis import freeze_hypothesis, register_hypothesis
from .sources import AnalysisSourceSpec
from .splits import SplitSpec, create_split_manifest


def _read_json(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _source_inputs(args, *, default_status: str):
    plain = list(args.run or []); encoded = list(args.source_spec or [])
    if plain and encoded:
        raise ValueError("--run ve --source-spec aynı çağrıda karıştırılamaz.")
    if encoded:
        result = []
        for value in encoded:
            try: run_dir, status = value.rsplit("=", 1)
            except ValueError as error: raise ValueError("--source-spec RUN_DIR=KNOWLEDGE_STATUS biçiminde olmalıdır.") from error
            result.append(AnalysisSourceSpec(run_dir, status))
        return result
    if not plain:
        raise ValueError("En az bir --run veya --source-spec gerekir.")
    return plain


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ParmTrade Stage-8 offline post-entry analysis lab")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build-dataset"); build.add_argument("--run", action="append"); build.add_argument("--source-spec", action="append"); build.add_argument("--output", required=True); build.add_argument("--split-spec", required=True); build.add_argument("--source-registry", required=True); build.add_argument("--knowledge-status", default="DEVELOPMENT", choices=("DEVELOPMENT", "VALIDATION", "PREVIOUSLY_SEEN", "UNTOUCHED_HOLDOUT"))
    reg = sub.add_parser("register-hypothesis"); reg.add_argument("--spec", required=True); reg.add_argument("--source-manifest", required=True); reg.add_argument("--config", required=True); reg.add_argument("--output", required=True)
    freeze = sub.add_parser("freeze-hypothesis"); freeze.add_argument("--spec", required=True); freeze.add_argument("--output", required=True)
    run = sub.add_parser("run-experiment"); run.add_argument("--run", action="append"); run.add_argument("--source-spec", action="append"); run.add_argument("--split-manifest", required=True); run.add_argument("--spec", required=True); run.add_argument("--split", default="DEV"); run.add_argument("--output", required=True); run.add_argument("--source-registry", required=True); run.add_argument("--knowledge-status", default="DEVELOPMENT")
    holdout = sub.add_parser("run-holdout"); holdout.add_argument("--run", action="append"); holdout.add_argument("--source-spec", action="append"); holdout.add_argument("--split-manifest", required=True); holdout.add_argument("--spec", required=True); holdout.add_argument("--output", required=True); holdout.add_argument("--source-registry", required=True); holdout.add_argument("--validation-result", required=True)
    args = parser.parse_args(argv)
    if args.command == "build-dataset":
        sources = _source_inputs(args, default_status=args.knowledge_status)
        snapshots, source_manifest = build_snapshot_research_dataset(sources, knowledge_status=args.knowledge_status, source_registry_path=args.source_registry)
        lifecycles = build_lifecycle_dataset(snapshots); raw = _read_json(args.split_spec)
        split = create_split_manifest(lifecycles, raw); root = initialize_analysis_run(output_root=args.output, source_manifest=source_manifest, split_manifest=split, analysis_config=AnalysisConfig().to_dict())
        print(root); return 0
    if args.command == "register-hypothesis":
        result = register_hypothesis(_read_json(args.spec), source_manifest_hash=stable_hash(_read_json(args.source_manifest)), config_hash=stable_hash(_read_json(args.config)))
        Path(args.output).write_text(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"); return 0
    if args.command == "freeze-hypothesis":
        result = freeze_hypothesis(_read_json(args.spec)); Path(args.output).write_text(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"); return 0
    knowledge_status = "UNTOUCHED_HOLDOUT" if args.command == "run-holdout" else args.knowledge_status
    sources = _source_inputs(args, default_status=knowledge_status)
    snapshots, _ = build_snapshot_research_dataset(sources, knowledge_status=knowledge_status, source_registry_path=args.source_registry); split = _read_json(args.split_manifest); spec = _read_json(args.spec)
    if args.command == "run-experiment":
        result = run_experiment(snapshots, split, spec, split_role=args.split); write_result(args.output, result); print(result["resultId"]); return 0
    result, _ledger = execute_holdout(snapshots, split, spec, validation_result_path=args.validation_result, output_root=args.output, source_registry_path=args.source_registry); print(result["resultId"]); return 0


if __name__ == "__main__":
    raise SystemExit(main())
