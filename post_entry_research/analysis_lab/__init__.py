"""Offline, leakage-safe Post-Entry Stage-8 analysis laboratory.

The package intentionally depends only on durable Stage 4--7 artifacts.  It is not
imported by the scanner or policy execution path.
"""
from .config import POST_ENTRY_ANALYSIS_ENGINE_VERSION, POST_ENTRY_ANALYSIS_SCHEMA_VERSION
from .dataset import build_lifecycle_dataset, build_policy_dataset, build_snapshot_research_dataset
from .experiments import execute_holdout, run_experiment
from .hypothesis import freeze_hypothesis, register_hypothesis
from .liquidity_oof import run_nested_oof_model_comparison
from .sources import AnalysisSourceSpec
from .splits import create_split_manifest

__all__ = [
    "POST_ENTRY_ANALYSIS_SCHEMA_VERSION", "POST_ENTRY_ANALYSIS_ENGINE_VERSION",
    "build_snapshot_research_dataset", "build_lifecycle_dataset", "build_policy_dataset",
    "create_split_manifest", "register_hypothesis", "freeze_hypothesis",
    "run_experiment", "execute_holdout",
    "AnalysisSourceSpec", "run_nested_oof_model_comparison",
]
