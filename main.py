import argparse
import copy
import functools
import hashlib
import json
import math
import os
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from requests.adapters import HTTPAdapter

from historical_market_data import DailyHistoricalCandleCache

from artifact_catalog import (
    artifact_catalog_contract, artifact_exists, logical_artifact_sha256, open_artifact_text,
    recover_incomplete_artifact_seals, resolve_artifact_path,
    rollback_artifact_seals_for_resume, seal_completed_run_artifacts,
)

from market_structure import (
    ENGINE_VERSION as MARKET_STRUCTURE_ENGINE_VERSION,
    SCHEMA_VERSION as MARKET_STRUCTURE_SCHEMA_VERSION,
    MarketStructureConfig, MarketStructureEngine,
)
from market_structure.role_lifecycle_kernel import (
    GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH,
    GEOMETRIC_SUPPORT_SELECTOR_VERSION,
    ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
    ROLE_LIFECYCLE_KERNEL_VERSION,
    ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH,
    ROLE_EPISODE_ORIGIN_VERSION,
    RoleLifecycleKernel,
)
from role_policy import (
    POLICY_MODE as ROLE_POLICY_MODE,
    POLICY_VERSION as ROLE_POLICY_VERSION,
    ROLE_POLICY_EVIDENCE_MANIFEST_HASH,
    ROLE_POLICY_EVIDENCE_MANIFEST,
    ROLE_POLICY_EVIDENCE_MANIFEST_VERSION,
    ROLE_POLICY_EPISODE_SCHEMA_VERSION,
    ROLE_POLICY_OBSERVE_MANIFEST_HASH,
    ROLE_POLICY_OUTCOME_SCHEMA_VERSION,
    ROLE_POLICY_MARKET_EPISODE_IDENTITY_VERSION,
    ROLE_POLICY_VALIDATION_SCHEMA_VERSION,
    build_policy_validation_report,
    evaluate_live_policy_episodes,
    evaluate_policy_episodes,
    evaluate_role_policy,
    rebuild_policy_episodes,
    update_live_policy_episodes,
)
from market_structure_projection import (
    MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
    MARKET_STRUCTURE_PROJECTION_VERSION,
    MARKET_STRUCTURE_ROLLING_HISTORY_SCOPE,
    build_market_structure_projection,
)
from market_structure_research import (
    HISTORICAL_CONTEXT_VERSION,
    HISTORICAL_LEVEL_REGISTRY_CACHE,
    HISTORICAL_LEVEL_REGISTRY_SEMANTIC_MANIFEST_HASH,
    HISTORICAL_LEVEL_REGISTRY_VERSION,
    HYPOTHESIS_VALIDATION_COLUMNS,
    MACRO_VALIDATION_COLUMNS,
    MACRO_QUALIFICATION_VERSION,
    MACRO_STRUCTURE_MEMORY_VERSION,
    MARKET_STRUCTURE_RESEARCH_VERSION,
    MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH,
    ROLE_VALIDATION_COLUMNS,
    ROLE_LIFECYCLE_VERSION,
    MarketStructureResearchConfig,
    build_explicit_zone_timestamp_sidecar,
    build_market_structure_memory_research_csv,
    iter_market_structure_memory_research_csv,
    build_pending_market_structure_first_touch_rows,
    build_market_structure_research_context,
    build_market_structure_validation,
    merge_recent_snapshot_with_historical_registry,
    validation_csv,
)
from market_structure_research.cache import HistoricalCandleCache
from market_structure_research.payload_store import (
    LazyHydratedMappingView,
    ResearchPayloadStore,
    artifact_storage_contract,
    validate_artifact_storage_contract,
    validate_run_artifact_references,
)
from market_structure_research.journal import (
    RUN_STORAGE_SCHEMA_VERSION,
    TIMELINE_JOURNAL_FILENAME,
    TIMELINE_METRICS_FILENAME,
    TimelineJournal,
)
from market_structure_research.lifecycle_storage import (
    LIFECYCLE_STORAGE_SCHEMA_VERSION,
    is_normalized_lifecycle_record,
    materialize_lifecycle_record,
    materialize_lifecycle_tree,
    normalize_lifecycle_tree,
)
from long_entry_policy import (
    CANDIDATE_OBSERVATION_VERSION,
    LONG_ELIGIBILITY_VERSION,
    LONG_ENTRY_VIEWS_MANIFEST_HASH,
    LONG_ENTRY_VIEWS_VERSION,
    LONG_LIFECYCLE_VERSION,
    PROD_4_ENFORCEMENT_SWITCH_VERSION,
    PROD_4_FILTER_MANIFEST_HASH,
    PROD_4_FILTER_MANIFEST_VERSION,
    build_candidate_observation,
    build_long_entry_views,
    build_prod4_candidate_contract,
    derive_prod4_feature_context,
    apply_long_lifecycle_step,
    new_long_live_store,
    rebuild_long_lifecycles,
    validate_long_live_store,
)

from tp_sl import (
    AMBIGUOUS_POLICIES, DEFAULT_AMBIGUOUS_POLICY, ENTRY_MODELS,
    ENTRY_SIGNAL_CLOSE, EXIT_DATA_UNAVAILABLE, RESULT_BASIS_GROSS,
    SCENARIO_BASIS_ATR, SIMULATION_DATA_UNAVAILABLE, SIMULATION_EVALUATED,
    SIMULATION_PENDING, TP_SL_SIMULATION_VERSION, price_levels_for_scenario,
    resolve_entry, scenario_matrix, simulate_tp_sl,
)

from api_quota import (
    API_QUOTA_TELEMETRY_VERSION, QUOTA_ADAPTIVE_PROBE,
    QUOTA_FIXED_PROFILE, QUOTA_OBSERVE_ONLY,
    QUOTA_MODES, TELEMETRY_FULL_TRACE, TELEMETRY_MODES, TELEMETRY_OFF,
    TELEMETRY_SUMMARY, QuotaEmergencyError, RateLimitTelemetry,
    discover_futures_request_weight_limit, normalize_quota_mode,
    normalize_telemetry_mode, request_stage,
)
from parallel_profiles import (
    MAX_POST_ENTRY_WORKERS, PARALLEL_PROFILE_VERSION, PROFILE_ORDER,
    PROFILE_TRANSITION_POINTS,
    AdaptiveProfileController,
    EndpointConcurrencyRegistry, ParallelExecutionConfig, PARALLEL_PROFILES,
    normalize_profile_name, profile_config,
)
from quota_benchmark import (
    QUOTA_BENCHMARK_VERSION, BENCHMARK_EVALUATION_ONLY, BENCHMARK_FULL_RUN,
    BENCHMARK_SCAN_ONLY,
    BENCHMARK_SCOPES, build_parallel_benchmark, normalize_scope,
)
from candidate_variants import (
    CANDIDATE_VARIANTS,
    build_candidate_variant_manifest, candidate_variant_summary,
    load_candidate_variant_artifacts,
    mark_active_at_range_end as mark_candidate_variants_active_at_range_end,
    rebuild_candidate_variant_lifecycles, write_candidate_variant_artifacts,
    write_candidate_variant_evaluation_artifacts,
)
from pareto_selection import (
    PARETO_SELECTION_ENGINE_VERSION,
    ParetoSelectionError,
    build_pending_first_touch_results,
    evaluate_first_touch_results,
    load_pareto_artifacts,
    mark_active_at_range_end as mark_pareto_active_at_range_end,
    pareto_selection_config_hash,
    rebuild_pareto_lifecycles,
    result_from_loaded_bundle as pareto_result_from_loaded_bundle,
    validate_pareto_metadata,
    write_pareto_artifacts,
)
from movement_viability import run_movement_viability
from mfe_path import build_mfe_path_analysis, write_mfe_path_artifacts
from live_operation import (
    build_live_operation_context,
    current_rvol as live_operation_current_rvol,
)
from feature_snapshot import (
    FEATURE_SNAPSHOT_CORE_VERSION,
    build_15m_base_feature_context, build_breakout_rvol_feature_context,
    build_candle_shape_feature_context, build_feature_snapshot_core,
    build_hourly_feature_context,
    build_oi_feature_context, feature_snapshot_json_contract,
)
from post_entry_research.config import DEFAULT_POST_ENTRY_CONFIG
from post_entry_research.registration import (
    REGISTRATION_REGISTERED, register_main_lifecycle_results,
    register_main_lifecycles_from_timeline,
)
from post_entry_research.acquisition import (
    PostEntryCancellationToken, PostEntryCollectionIrrecoverableError,
    PostEntryMarketDataProvider,
)
from post_entry_research.collector import run_post_entry_collection_pass
from post_entry_research.market_structure_snapshot import (
    POST_ENTRY_MARKET_STRUCTURE_PROJECTION,
    build_post_entry_market_structure_persistence,
)
from post_entry_research.target_aware_structure import build_target_aware_structure
from post_entry_research.downside_target_aware_structure import (
    build_downside_target_aware_structure,
)
from post_entry_research.state_store import PostEntryTrackerStateStore
from post_entry_research.tracker import PostEntryTrackerRepository
from post_entry_research.scheduler import (
    get_due_snapshot_obligations, group_due_obligations_by_symbol_and_time,
)
from post_entry_research.temporal_prefetch import (
    ATTESTATION_SCHEMA_VERSION,
    MANIFEST_FILENAME as POST_ENTRY_TEMPORAL_CACHE_MANIFEST_FILENAME,
    POST_ENTRY_CACHE_DEFAULT_MODE, PostEntryTemporalPrefetch,
    normalize_post_entry_cache_mode, _load_attestation, _initialize_cache_manifest,
)
from post_entry_research.artifact_conflicts import (
    assert_no_artifact_conflicts, assert_no_numbered_conflict_copies,
)
from post_entry_research.durability import fsync_parent_directory
from post_entry_research.micro_integration import run_micro_reversal_research_pass
from post_entry_research.universal_5m import run_universal_5m_artifacts
from post_entry_research.profit_management.v1_state import run_v1_trigger_projection
from post_entry_research.profit_management.micro_burst import run_v1_micro_1m_artifacts
from post_entry_research.profit_management.micro_labels import run_v1_micro_execution_label_artifacts
from post_entry_research.q10_reversal_native import Q10FiveMinuteSource, run_q10_reversal_native_artifacts
from post_entry_research.structural_provenance import run_structural_provenance_artifacts
from post_entry_research.quality_attestation import run_phase11_quality_attestation_artifacts

STAGE20_VERSION = "1.1"
MARKET_STRUCTURE_INTEGRATION_VERSION = MARKET_STRUCTURE_PROJECTION_VERSION
MARKET_STRUCTURE_DECISION_IMPACT = "SHADOW_ONLY"
MARKET_STRUCTURE_FETCH_LIMIT = 200
MARKET_STRUCTURE_BACKTEST_WARMUP_DAYS = 30
MARKET_STRUCTURE_BACKTEST_PAGE_LIMIT = 1500
MARKET_STRUCTURE_STATUS_AVAILABLE = "AVAILABLE"
MARKET_STRUCTURE_STATUS_PARTIAL = "PARTIAL"
MARKET_STRUCTURE_STATUS_UNAVAILABLE = "UNAVAILABLE"
MARKET_STRUCTURE_CONFIG = MarketStructureConfig()
MARKET_STRUCTURE_ENGINE = MarketStructureEngine(MARKET_STRUCTURE_CONFIG)


def _research_feature_flag(name):
    return str(os.getenv(name, "")).strip().lower() in {"1", "true", "yes", "on"}


def _prod4_enforcement_flag():
    """Default disabled; only an explicit true value enables LONG enforcement."""

    value = os.getenv("PROD4_LONG_ENTRY_ENABLED")
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED = _prod4_enforcement_flag()


MARKET_STRUCTURE_RESEARCH_CONFIG = MarketStructureResearchConfig(
    historical_structure_context_enabled=_research_feature_flag(
        "HISTORICAL_STRUCTURE_CONTEXT_ENABLED"
    ),
    macro_structure_memory_enabled=_research_feature_flag(
        "MACRO_STRUCTURE_MEMORY_ENABLED"
    ),
    role_lifecycle_research_enabled=_research_feature_flag(
        "ROLE_LIFECYCLE_RESEARCH_ENABLED"
    ),
    shadow_directional_v2_enabled=_research_feature_flag(
        "SHADOW_DIRECTIONAL_V2_ENABLED"
    ),
    historical_level_registry_enabled=_research_feature_flag(
        "HISTORICAL_LEVEL_REGISTRY_ENABLED"
    ),
)
HISTORICAL_STRUCTURE_CONTEXT_ENABLED = (
    MARKET_STRUCTURE_RESEARCH_CONFIG.historical_structure_context_enabled
)
MACRO_STRUCTURE_MEMORY_ENABLED = (
    MARKET_STRUCTURE_RESEARCH_CONFIG.macro_structure_memory_enabled
)
HISTORICAL_LEVEL_REGISTRY_ENABLED = (
    MARKET_STRUCTURE_RESEARCH_CONFIG.historical_level_registry_enabled
)
ROLE_LIFECYCLE_RESEARCH_ENABLED = (
    MARKET_STRUCTURE_RESEARCH_CONFIG.role_lifecycle_research_enabled
)
SHADOW_DIRECTIONAL_V2_ENABLED = (
    MARKET_STRUCTURE_RESEARCH_CONFIG.shadow_directional_v2_enabled
)
MARKET_STRUCTURE_HISTORICAL_CANDLE_CACHE = HistoricalCandleCache()

BASE_DIR = Path(__file__).resolve().parent
DATASET_ROLES = (
    "DISCOVERY", "VALIDATION", "UNTOUCHED_VALIDATION", "CONTROL",
    "SMOKE_INTEGRITY_RERUN",
)
PRE_ENTRY_CONTEXT_DATASET_ROLES = frozenset({
    "UNTOUCHED_VALIDATION", "SMOKE_INTEGRITY_RERUN",
})
CLEAN_GIT_LINEAGE_DATASET_ROLES = PRE_ENTRY_CONTEXT_DATASET_ROLES
STATE_PATH = BASE_DIR / "scanner_state.json"
HISTORY_PATH = BASE_DIR / "signal_history.json"
RESULTS_PATH = BASE_DIR / "scan_results.json"
HISTORICAL_RUNS_PATH = BASE_DIR / "historical_runs"
BACKTEST_RUNS_PATH = BASE_DIR / "backtest_runs"
POST_ENTRY_TRACKER_STATE_FILENAME = "post_entry_tracker_state.json"
POST_ENTRY_API_QUOTA_SUMMARY_FILENAME = "post_entry_api_quota_summary.json"
LONG_LIFECYCLE_HISTORY_FILENAME = "long_lifecycle_history.json"
POST_ENTRY_CONFIG = DEFAULT_POST_ENTRY_CONFIG
POST_ENTRY_TIMELINE_REUSE_ENRICHMENT_ENABLED = True


def role_policy_untouched_validation_locked(dataset_role):
    """Keep the preregistered policy hypotheses sealed until power is frozen."""

    return (
        str(dataset_role or "").upper() == "UNTOUCHED_VALIDATION"
        and ROLE_POLICY_EVIDENCE_MANIFEST.get("untouchedValidationMayOpen")
        is not True
    )


def role_policy_prereg_locked_report(dataset_role):
    """Metadata-only audit row; it deliberately inspects no policy episodes."""

    return {
        **role_policy_validation_identity(),
        "validationStatus": "BLOCKED_PREREG_NOT_READY",
        "enforcementAllowed": False,
        "datasetRole": str(dataset_role),
        "episodeInspectionPerformed": False,
        "counterfactualOutcomeEvaluationPerformed": False,
        "clusteredBootstrapStatus": "BLOCKED_NOT_RUN",
        "hypotheses": {},
        "reason": "FROZEN_CLUSTER_POWER_REQUIREMENTS_NOT_READY",
    }

SPOT_SYMBOL_ALIASES = {
    "1000PEPEUSDT": "PEPEUSDT",
    "1000BONKUSDT": "BONKUSDT",
    "1000SHIBUSDT": "SHIBUSDT",
}

# Symbols listed here remain excluded even when Binance returns them in its
# dynamic Futures catalog.  They have known data-quality issues in backtests.
EXCLUDED_FUTURES_SYMBOLS = frozenset({"GAIBUSDT"})

FUTURES_BASE_URL = "https://fapi.binance.com"
SPOT_BASE_URL = "https://api.binance.com"

MIN_QUOTE_VOLUME_24H = 10_000_000
MIN_PRICE_CHANGE_1H_PCT = 1.5
MAX_PRICE_CHANGE_1H_PCT = 10.0
MIN_ATR_PCT_1H = 1.0
MIN_RELATIVE_VOLUME_15M = 1.5
MIN_NORMALIZED_MOVE_ATR = 1.0

LEGACY_CANDIDATE_ELIGIBILITY_VERSION = "candidate-prod-v1"
CANDIDATE_ELIGIBILITY_VERSION = "candidate-prod-v2"

CONFIRMED_MIN_PRICE_CHANGE_1H_PCT = 1.5
CONFIRMED_MIN_RELATIVE_VOLUME_15M = 2.5
CONFIRMED_MIN_NORMALIZED_MOVE_ATR = 1.5

NEW_POSITION_OI_THRESHOLD_PCT = 5.0
SHORT_COVERING_OI_THRESHOLD_PCT = -3.0

NEGATIVE_FUNDING_THRESHOLD_PCT = -0.01
MILD_POSITIVE_FUNDING_THRESHOLD_PCT = 0.02
EXTREME_POSITIVE_FUNDING_THRESHOLD_PCT = 0.05

REQUEST_TIMEOUT_SECONDS = 12
MAX_RETRIES = 3
CONCURRENT_WORKERS = 6
HISTORICAL_TICKER_WORKERS = 8
FUNDING_WORKERS = 4
DETAILED_ANALYSIS_WORKERS = 8
MAX_HISTORICAL_WORKERS = 16
KLINE_CONCURRENCY = 8
FUNDING_CONCURRENCY = 4
OI_CONCURRENCY = 6
SPOT_CONCURRENCY = 4
MAX_HISTORICAL_AGE_DAYS = 30
HISTORICAL_DATA_ADAPTERS_ENABLED = True
LIVE_MODE = "LIVE"
HISTORICAL_MODE = "HISTORICAL"
BATCH_HISTORICAL_MODE = "BATCH_HISTORICAL"
RUN_STATUS_RUNNING = "RUNNING"
RUN_STATUS_FINALIZING = "FINALIZING"
RUN_STATUS_FINALIZATION_FAILED = "FINALIZATION_FAILED"
RUN_STATUS_COMPLETED = "COMPLETED"
FINALIZATION_CONTRACT_VERSION = "1.0"
MAX_BATCH_POINTS = 500
BATCH_CONTINUITY_GRACE_STEPS = 1
LONG = "LONG"
SHORT = "SHORT"
OUTCOME_PENDING = "PENDING"
OUTCOME_EVALUATED = "EVALUATED"
OUTCOME_DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
OUTCOME_HORIZONS_MINUTES = {"15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240}
OUTCOME_EXCURSION_HORIZONS_MINUTES = {"1h": 60, "4h": 240}
FIFTEEN_MINUTES_MS = 15 * 60_000
BREAKOUT_RESISTANCE_LOOKBACK_CANDLES = 20
BREAKOUT_EVENT_SEARCH_CANDLES = 8
BREAKOUT_OBSERVATION_WINDOW_CANDLES = 30
BREAKOUT_ATTEMPT_HOLDING = "HOLDING"
BREAKOUT_ATTEMPT_FAILED = "FAILED"
BREAKOUT_TRACKING_COMPLETE = "COMPLETE"
BREAKOUT_TRACKING_GAP = "GAP"
BREAKOUT_TRACKING_UNKNOWN_LEGACY = "UNKNOWN_LEGACY"
MINIMUM_CLOSED_15M_CANDLES = 28
PRICE_CHANGE_WINDOW_CANDLES = 4
MINIMUM_HOURLY_CANDLES = 51
HISTORICAL_HOURLY_FETCH_LIMIT = 70
HISTORICAL_VOLUME_WINDOW_HOURS = 24
OI_SAMPLE_COUNT = 5
LIVE_OPERATION_OI_SAMPLE_COUNT = 7
OI_WINDOW_MINIMUM_MINUTES = 55
OI_WINDOW_MAXIMUM_MINUTES = 65
SPOT_RVOL_LOOKBACK_CANDLES = 20
SCHEMA_VERSION = "2.0"
MODEL_VERSION = "1.4.0"
LEGACY_SCORE_VERSION = "1.x"
SHADOW_SCORE_VERSION = "2.0-shadow"
DECISION_MODE = "LEGACY"
LEGACY_SCHEMA_VERSION = "1.x-legacy"
UNKNOWN_LEGACY_MODEL_VERSION = "UNKNOWN_LEGACY"

FEATURE_OWNERSHIP = {
    "normalizedMove1h": ["opportunity"],
    "relativeVolume15m": ["opportunity"],
    "breakoutCandleRvol15m": ["opportunity"],
    "quoteVolume24h": ["opportunity"],
    "openInterestChange1hPct": ["opportunity"],
    "takerBuyShare1hPct": ["opportunity"],
    "cvdDeltaRatio1hPct": ["opportunity"],
    "breakoutHolding": ["setupQuality"],
    "breakoutFreshness": ["setupQuality"],
    "trend1h": ["setupQuality"],
    "spotConfirmation": ["setupQuality"],
    "positioningScenario": ["setupQuality"],
    "initialSetupHolding": ["setupQuality"],
    "latestBreakoutAttemptHolding": ["setupQuality"],
    "breakoutAttemptCount": ["setupQuality"],
    "retestCount": ["setupQuality"],
    "emaDistanceAtr": ["risk"],
    "breakoutExtensionAtr": ["risk"],
    "fundingRatePct": ["risk"],
    "excessVolatilityRisk": ["risk"],
    "buyerAbsorptionRisk": ["risk"],
    "leverageOnlyMove": ["risk"],
    "dataQuality": ["confidence"],
    "oiDataAvailable": ["confidence"],
    "fundingDataAvailable": ["confidence"],
    "spotDataAvailable": ["confidence"],
    "spotDataQuality": ["confidence"],
    "timeAlignmentAvailable": ["confidence"],
    "openInterestWindowMinutes": ["confidence"],
}

MODEL_INPUT_FEATURES = frozenset({
    "normalizedMove1h", "relativeVolume15m", "breakoutCandleRvol15m",
    "quoteVolume24h", "openInterestChange1hPct", "takerBuyShare1hPct",
    "cvdDeltaRatio1hPct", "breakoutHolding", "breakoutFreshness", "trend1h",
    "spotConfirmation", "positioningScenario", "initialSetupHolding",
    "latestBreakoutAttemptHolding", "breakoutAttemptCount", "retestCount",
    "emaDistanceAtr",
    "breakoutExtensionAtr", "fundingRatePct", "excessVolatilityRisk",
    "buyerAbsorptionRisk", "leverageOnlyMove", "dataQuality", "oiDataAvailable",
    "fundingDataAvailable", "spotDataAvailable", "spotDataQuality",
    "timeAlignmentAvailable", "openInterestWindowMinutes",
})

FEATURE_DEFINITIONS = {
    name: {
        "owner": owners[0],
        "source": (
            "data_quality" if owners[0] == "confidence"
            else "risk_metrics" if owners[0] == "risk"
            else "scanner_result"
        ),
        "missingPolicy": "UNAVAILABLE",
    }
    for name, owners in FEATURE_OWNERSHIP.items()
}
ALLOWED_FEATURE_OWNERS = frozenset({
    "opportunity", "setupQuality", "risk", "confidence",
})

# A small number of raw features have two explicitly different interpretations.
# Primary ownership stays frozen; risk uses only the documented secondary transform.
FEATURE_DEFINITIONS["quoteVolume24h"].update({
    "secondaryOwners": ["risk"],
    "sharedOwnershipReason": (
        "Liquidity can increase movement capacity while low liquidity independently "
        "raises entry and execution risk."
    ),
    "differentTransformations": {
        "opportunity": "higher quote volume increases movement capacity",
        "risk": "lower quote volume increases liquidity risk",
    },
})
FEATURE_DEFINITIONS["spotConfirmation"].update({
    "secondaryOwners": ["risk"],
    "sharedOwnershipReason": (
        "Spot confirmation measures setup quality, while weak spot participation can "
        "independently indicate leverage-only entry risk."
    ),
    "differentTransformations": {
        "setupQuality": "stronger spot confirmation improves structure quality",
        "risk": "weak or absent spot participation increases leverage-only risk",
    },
})
FEATURE_DEFINITIONS["positioningScenario"].update({
    "secondaryOwners": ["risk"],
    "sharedOwnershipReason": (
        "Positioning coherence describes setup quality, while crowding and weak "
        "participation independently affect entry risk."
    ),
    "differentTransformations": {
        "setupQuality": "coherent positioning improves technical setup quality",
        "risk": "crowded or weak positioning increases entry risk",
    },
})

SHADOW_SCORE_NAMES = ("opportunity", "setupQuality", "risk", "confidence")

OPPORTUNITY_CLASSIFICATION_VERSION = "1.0-shadow"
OPPORTUNITY_PRIMARY_TYPES = (
    "QUALITY_BREAKOUT",
    "SPOT_LED_BREAKOUT",
    "PRE_BREAKOUT_MOMENTUM",
    "BREAKOUT_RETEST",
    "SQUEEZE_SETUP",
    "SPECULATIVE_ACCELERATION",
    "UNCLASSIFIED",
)
OPPORTUNITY_TYPE_PRIORITY = (
    "SQUEEZE_SETUP",
    "SPOT_LED_BREAKOUT",
    "BREAKOUT_RETEST",
    "QUALITY_BREAKOUT",
    "PRE_BREAKOUT_MOMENTUM",
    "SPECULATIVE_ACCELERATION",
    "UNCLASSIFIED",
)
OPPORTUNITY_TAG_NAMES = (
    "SPOT_LED",
    "FUTURES_LED",
    "NEGATIVE_FUNDING",
    "OI_EXPANDING",
    "OI_CONTRACTING",
    "LONG_CROWDED",
    "EARLY_STAGE",
    "OVEREXTENDED",
    "ABSORPTION_RISK",
    "FAILED_LATEST_ATTEMPT",
    "INITIAL_BREAKOUT_HOLDING",
    "EXHAUSTION_RISK",
    "FAILED_SETUP",
)
# All classifier thresholds are versioned and hashed. The classifier is intentionally
# based only on raw/derived market features; legacy or shadow scores are forbidden inputs.
OPPORTUNITY_CLASSIFICATION_RULES = {
    "squeeze": {
        "maximumFundingRatePct": NEGATIVE_FUNDING_THRESHOLD_PCT,
        "minimumOpenInterestChangePct": NEW_POSITION_OI_THRESHOLD_PCT,
        "minimumTakerBuyShare1hPct": 52.0,
        "requiresBreakoutHolding": True,
    },
    "spotLed": {
        "statuses": ["STRONG", "MODERATE"],
        "minimumSpotRvol": 1.5,
        "minimumSpotToFuturesRvolRatio": 0.90,
        "requiresBreakoutHolding": True,
    },
    "breakoutRetest": {
        "minimumRetestCount": 1,
        "requiresInitialHolding": True,
        "requiresLatestAttemptHolding": True,
    },
    "qualityBreakout": {
        "freshness": ["FRESH_BREAKOUT", "RECENT_BREAKOUT"],
        "trend": ["BULLISH", "IMPROVING"],
        "requiresBreakoutHolding": True,
        "requiresLatestAttemptNotFailed": True,
        "forbiddenRiskFeatures": [
            "buyerAbsorptionRisk", "leverageOnlyMove", "excessVolatilityRisk",
        ],
    },
    "preBreakoutMomentum": {
        "minimumNormalizedMove": MIN_NORMALIZED_MOVE_ATR,
        "minimumFuturesRvol": MIN_RELATIVE_VOLUME_15M,
        "requiresBreakoutHolding": False,
        "forbiddenFreshness": ["FAILED_BREAKOUT"],
        "requiresNoFailedLatestAttempt": True,
    },
    "speculativeAcceleration": {
        "riskFeaturesAny": [
            "excessVolatilityRisk", "buyerAbsorptionRisk", "leverageOnlyMove",
        ],
        "minimumNormalizedMoveFallback": 3.0,
        "minimumFuturesRvolFallback": 3.0,
        "weakSpotStatuses": ["WEAK", "ABSENT", "UNAVAILABLE", "TIME_MISMATCH"],
    },
    "tags": {
        "spotLedMinimumRatio": 0.90,
        "futuresLedMinimumRvol": 3.0,
        "futuresLedMaximumSpotToFuturesRatio": 0.75,
        "oiExpansionThresholdPct": 0.0,
        "oiContractionThresholdPct": 0.0,
        "longCrowdingFundingPct": EXTREME_POSITIVE_FUNDING_THRESHOLD_PCT,
        "earlyStageFreshness": ["FRESH_BREAKOUT", "RECENT_BREAKOUT"],
        "earlyStageMaximumBars": 1,
        "overextendedEmaDistanceAtr": 2.0,
        "overextendedBreakoutExtensionAtr": 1.25,
    },
}

MARKET_PHASE_VERSION = "1.0.1-shadow"
SNAPSHOT_OUTCOME_VERSION = "1.1"
SNAPSHOT_OUTCOME_LEGACY_VERSION = "1.0"
SUPPORTED_SNAPSHOT_OUTCOME_VERSIONS = frozenset({
    SNAPSHOT_OUTCOME_LEGACY_VERSION,
    SNAPSHOT_OUTCOME_VERSION,
})
SNAPSHOT_REFERENCE_PRICE_BASIS = "SNAPSHOT_ANALYSIS_PRICE"
SNAPSHOT_TRADING_DAY_BASIS = "UTC"
TP_SL_ENTRY_MODEL_VERSION = "1.0"
TP_SL_COST_MODEL_VERSION = "NONE"
TP_SL_RESULT_BASIS = RESULT_BASIS_GROSS
TP_SL_ENTRY_MODELS = tuple(ENTRY_MODELS)
TP_SL_AMBIGUOUS_POLICIES = tuple(AMBIGUOUS_POLICIES)
TP_SL_DEFAULT_AMBIGUOUS_POLICY = DEFAULT_AMBIGUOUS_POLICY
TP_SL_UNIVERSE_LIFECYCLE = "LIFECYCLE"
TP_SL_UNIVERSE_SNAPSHOT = "SNAPSHOT"
TP_SL_UNIVERSES = (TP_SL_UNIVERSE_LIFECYCLE, TP_SL_UNIVERSE_SNAPSHOT)
TP_SL_LIFECYCLE_ARTIFACT = "lifecycle_tp_sl_simulations.jsonl"
TP_SL_SNAPSHOT_ARTIFACT = "snapshot_tp_sl_simulations.jsonl"
TP_SL_SUMMARY_ARTIFACT = "tp_sl_simulation_summary.json"
# Only raw technical/model-input values belong in `features`. Classifier and
# state-machine outputs have explicit `prediction` / `lifecycleContext` homes.
SNAPSHOT_OUTCOME_FEATURE_FIELDS = (
    "normalizedMove1h", "relativeVolume15m", "breakoutCandleRvol15m",
    "atr14_1h", "quoteVolume24h", "openInterestChange1hPct", "openInterestWindowMinutes",
    "oiDataAvailable", "oiNow", "oi15mAgo", "oi30mAgo", "oiReturn15m",
    "absOiReturn15m", "oiDirection", "oiAcceleration15",
    "takerBuyShare15mPct", "takerBuyShare1hPct",
    "cvdDeltaRatio1hPct", "fundingRatePct", "fundingDataAvailable",
    "emaDistanceAtr", "breakoutExtensionAtr", "breakoutFreshness",
    "breakoutHolding", "barsSinceBreakout", "breakoutLevel",
    "initialBreakoutLevel", "latestBreakoutLevel", "initialSetupHolding",
    "latestBreakoutAttemptHolding", "breakoutAttemptCount", "retestCount",
    "spotRvol15m", "spotConfirmation", "spotDataAvailable",
    "spotPairAvailable", "spotObservationAvailable", "spotUnavailableReason",
    "spotContextState", "spotRvol15mNow", "spotRvol15m15mAgo",
    "futuresRvol15mNow", "futuresRvol15m15mAgo",
    "spotFuturesRvolSpread", "spotFuturesRvolSpreadDelta15",
    "spotDataQuality", "timeAlignmentAvailable", "trend1h",
    "excessVolatilityRisk", "buyerAbsorptionRisk", "leverageOnlyMove",
    "positioningScenario", "dataQuality",
)
SNAPSHOT_OUTCOME_PREDICTION_FIELDS = (
    "legacyScore", "scores", "scoreVersion", "decisionScoreVersion",
    "opportunityType", "opportunityTags", "opportunityReasonCodes",
    "classificationQuality", "opportunityClassificationVersion",
    "marketPhaseCandidate", "marketPhaseReasonCodes", "marketPhaseVersion",
    "dataQuality",
)
SNAPSHOT_OUTCOME_LIFECYCLE_CONTEXT_FIELDS = (
    "signalEvent", "effectiveOpportunityType", "effectiveOpportunityTags",
    "effectiveOpportunityReasonCodes", "effectiveMarketPhase",
    "effectiveMarketPhaseReasonCodes", "phaseConfirmationCount",
)
SNAPSHOT_OUTCOME_V1_STATEFUL_FEATURE_FIELDS = (
    "scoreVersion", "decisionScoreVersion",
    "opportunityType", "opportunityTags", "opportunityReasonCodes",
    "classificationQuality", "opportunityClassificationVersion",
    "marketPhaseCandidate", "marketPhase", "marketPhaseReasonCodes",
    "marketPhaseVersion", "phaseConfirmationCount",
)
SNAPSHOT_OUTCOME_V1_FEATURE_FIELDS = (
    "signalStatus", "legacyScore", "scores", "scoreVersion",
    "setupType", "positioningScenario", "opportunityType",
    "opportunityTags", "opportunityReasonCodes", "classificationQuality",
    "marketPhaseCandidate", "marketPhase", "marketPhaseReasonCodes",
    "normalizedMove1h", "atr14_1h", "relativeVolume15m", "breakoutCandleRvol15m",
    "openInterestChange1hPct", "takerBuyShare15mPct", "takerBuyShare1hPct",
    "cvdDeltaRatio1hPct", "fundingRatePct", "emaDistanceAtr",
    "breakoutExtensionAtr", "breakoutFreshness", "breakoutLevel",
    "initialBreakoutLevel", "latestBreakoutLevel", "initialSetupHolding",
    "latestBreakoutAttemptHolding", "breakoutAttemptCount", "retestCount",
    "spotRvol15m", "spotConfirmation", "spotDataQuality", "trend1h",
    "excessVolatilityRisk", "buyerAbsorptionRisk", "leverageOnlyMove",
    "dataQuality",
)
SNAPSHOT_OUTCOME_STATEFUL_FEATURE_FIELDS = frozenset({
    "marketPhase", "marketPhaseCandidate", "marketPhaseReasonCodes",
    "opportunityType", "opportunityTags", "opportunityReasonCodes",
    "classificationQuality", "phaseConfirmationCount",
})
MARKET_PHASES = (
    "IGNITION", "EXPANSION", "ACCEPTANCE", "DECAY", "EXHAUSTION", "FAILED",
)
MARKET_PHASE_TRANSITIONS = {
    "IGNITION": ("EXPANSION", "FAILED"),
    "EXPANSION": ("ACCEPTANCE", "DECAY", "EXHAUSTION", "FAILED"),
    "ACCEPTANCE": ("EXPANSION", "DECAY", "FAILED"),
    "DECAY": ("EXPANSION", "EXHAUSTION", "FAILED"),
    "EXHAUSTION": ("DECAY", "FAILED"),
    "FAILED": (),
}
# Confirmation is transition-specific so initial expansion can be recognized quickly while
# recovery back into expansion remains deliberately conservative.
PHASE_CONFIRMATION_STEPS = {
    "IGNITION->EXPANSION": 1,
    "IGNITION->FAILED": 1,
    "EXPANSION->ACCEPTANCE": 2,
    "EXPANSION->DECAY": 2,
    "EXPANSION->EXHAUSTION": 2,
    "EXPANSION->FAILED": 1,
    "ACCEPTANCE->EXPANSION": 2,
    "ACCEPTANCE->DECAY": 2,
    "ACCEPTANCE->FAILED": 1,
    "DECAY->EXPANSION": 2,
    "DECAY->EXHAUSTION": 2,
    "DECAY->FAILED": 1,
    "EXHAUSTION->DECAY": 2,
    "EXHAUSTION->FAILED": 1,
}
# Raw-feature rules only. Shadow/legacy scores are intentionally excluded.
MARKET_PHASE_INFERENCE_RULES = {
    "expansion": {
        "minimumNormalizedMove": 1.5,
        "minimumFuturesRvol": 2.0,
        "minimumTakerBuySharePct": 52.0,
        "minimumCvdDeltaRatioPct": 0.0,
        "minimumAbsoluteEvidenceCount": 3,
        "minimumStrengtheningEvidenceCount": 2,
        "normalizedMoveIncreaseRatio": 0.10,
        "futuresRvolIncreaseRatio": 0.15,
        "takerBuyIncreasePoints": 2.0,
        "cvdIncreasePoints": 3.0,
        "openInterestIncreasePoints": 2.0,
    },
    "acceptance": {
        "minimumRetestCount": 1,
        "minimumNormalizedMove": 1.0,
        "minimumFuturesRvol": 1.5,
        "requiresInitialHolding": True,
        "requiresLatestAttemptNotFailed": True,
    },
    "decay": {
        "minimumWeakeningEvidenceCount": 2,
        "normalizedMoveDropRatio": 0.15,
        "futuresRvolDropRatio": 0.20,
        "takerBuyDropPoints": 3.0,
        "cvdDropPoints": 5.0,
        "openInterestDropPoints": 3.0,
        "weakTakerBuySharePct": 50.0,
        "weakCvdDeltaRatioPct": 0.0,
        "weakOpenInterestChangePct": 0.0,
    },
    "exhaustion": {
        "minimumDerivedRiskCount": 1,
        "minimumWeakeningEvidenceCount": 1,
        "immediateDerivedRiskCount": 2,
        "emaDistanceRiskAtr": 2.5,
        "breakoutExtensionRiskAtr": 1.5,
        "fundingCrowdingPct": EXTREME_POSITIVE_FUNDING_THRESHOLD_PCT,
    },
    "exhaustionRecovery": {
        "candidateWhenPressureCools": "DECAY",
    },
    "reExpansion": {
        "minimumStrengtheningEvidenceCount": 2,
        "minimumAbsoluteEvidenceCount": 3,
        "requiresHolding": True,
        "requiresNoDerivedRisk": True,
    },
    "failed": {
        "freshness": ["FAILED_BREAKOUT"],
        "requiresKnownAttemptForInitialFailure": True,
    },
}

MARKET_PHASE_REASON_CODE_POLICY = {
    "reExpansion": {
        "normalizedMove": "MOMENTUM_REACCELERATING",
        "relativeVolume": "RVOL_REACCELERATING",
        "takerParticipation": "PARTICIPATION_REACCELERATING",
        "cvdParticipation": "PARTICIPATION_REACCELERATING",
        "openInterest": "PARTICIPATION_REACCELERATING",
        "summary": "ACCEPTED_BREAKOUT_REENTERING_EXPANSION",
    },
    "exhaustionRecovery": (
        "EXHAUSTION_PRESSURE_COOLING",
        "EXHAUSTION_RISKS_REDUCED",
    ),
}

# Legacy-aligned derived risk thresholds. These values are shared by legacy labels,
# blockers and the V2 shadow feature extraction so the conditions cannot drift.
EXCESS_VOLATILITY_NORMALIZED_MOVE_ATR = 3.5
LEVERAGE_ONLY_MIN_FUTURES_RVOL = 3.0
LEVERAGE_ONLY_MAXIMUM_SPOT_RVOL = 1.0
BUYER_ABSORPTION_MINIMUM_TAKER_BUY_SHARE_PCT = 60.0
BUYER_ABSORPTION_MINIMUM_UPPER_WICK_RATIO = 0.35
BUYER_ABSORPTION_MAXIMUM_CLOSE_LOCATION = 0.65

# Every mapping and threshold used by calculate_shadow_scores() is versioned here.
# Changing any nested value changes model configHash without activating V2 decisions.
SHADOW_SCORE_TRANSFORMS = {
    "opportunity": {
        "normalizedMomentumRange": [1.0, 3.5],
        "futuresRvolRange": [1.5, 5.0],
        "breakoutRvolRange": [1.0, 5.0],
        "missingBreakoutRvolRatio": 0.0,
        "liquidityBands": [
            {"minimum": 250_000_000, "ratio": 1.0},
            {"minimum": 100_000_000, "ratio": 0.8},
            {"minimum": 25_000_000, "ratio": 0.5},
            {"minimum": 0, "ratio": 0.2},
        ],
        "openInterestMovementScalePct": 10.0,
        "takerParticipationRange": [50.0, 60.0],
        "cvdParticipationRange": [0.0, 20.0],
    },
    "setupQuality": {
        "freshnessRatios": {
            "FRESH_BREAKOUT": 1.0, "RECENT_BREAKOUT": 0.85,
            "LATE_BREAKOUT": 0.60, "LATE_BREAKOUT_2": 0.60,
            "LATE_BREAKOUT_3": 0.45, "STALE_BREAKOUT": 0.20,
            "NO_BREAKOUT": 0.30, "FAILED_BREAKOUT": 0.0,
        },
        "trendRatios": {
            "BULLISH": 1.0, "IMPROVING": 0.65, "NEUTRAL_OR_BEARISH": 0.20,
        },
        "spotRatios": {
            "STRONG": 1.0, "MODERATE": 0.75, "WEAK": 0.40,
            "ABSENT": 0.15, "NO_SPOT_PAIR": 0.50,
        },
        "positioningRatios": {
            "FRESH_LONG_MOMENTUM": 1.0,
            "SHORT_SQUEEZE_SETUP": 0.95,
            "SHORT_PRESSURE_ABSORBED": 0.80,
            "SHORT_COVERING_IN_PROGRESS": 0.45,
            "WEAK_PARTICIPATION": 0.15,
            "MIXED_POSITIONING": 0.40,
        },
        "booleanRatios": {"false": 0.0, "true": 1.0},
        "attemptCountRatios": {
            "zeroOrLess": 0.25, "one": 1.0, "two": 0.75,
            "three": 0.50, "fourOrMore": 0.25,
        },
        "attemptCountThresholds": {"one": 1, "two": 2, "three": 3},
        "retestCountRatios": {
            "zeroOrLess": 0.40, "one": 1.0, "two": 0.80,
            "three": 0.60, "fourOrMore": 0.40,
        },
        "retestCountThresholds": {"one": 1, "two": 2, "three": 3},
    },
    "risk": {
        "emaDistanceRangeAtr": [0.0, 3.0],
        "breakoutExtensionRangeAtr": [0.0, 2.0],
        "missingBreakoutExtensionRatio": 0.0,
        "fundingCrowdingRangePct": [0.0, 0.10],
        "fundingCrowdingPositiveFloorPct": 0.0,
        "positioningRatios": {
            "SHORT_SQUEEZE_SETUP": 0.25,
            "SHORT_PRESSURE_ABSORBED": 0.35,
            "FRESH_LONG_MOMENTUM": 0.45,
            "SHORT_COVERING_IN_PROGRESS": 0.60,
            "WEAK_PARTICIPATION": 0.80,
            "MIXED_POSITIONING": 0.50,
        },
        "liquidityBands": [
            {"minimum": 250_000_000, "ratio": 0.0},
            {"minimum": 100_000_000, "ratio": 0.20},
            {"minimum": 25_000_000, "ratio": 0.50},
            {"minimum": 0, "ratio": 1.0},
        ],
        "spotRatios": {
            "STRONG": 0.0, "MODERATE": 0.20, "WEAK": 0.55,
            "ABSENT": 0.85, "NO_SPOT_PAIR": 0.35,
        },
        "derivedRiskRatios": {"false": 0.0, "true": 1.0},
    },
    "confidence": {
        "dataQualityRatios": {"COMPLETE": 1.0, "PARTIAL": 0.35},
        "spotDataQualityRatios": {
            "AVAILABLE": 1.0, "NOT_APPLICABLE": 1.0, "UNAVAILABLE": 0.0,
        },
        "booleanRatios": {"false": 0.0, "true": 1.0},
        "oiWindowMinimumMinutes": OI_WINDOW_MINIMUM_MINUTES,
        "oiWindowMaximumMinutes": OI_WINDOW_MAXIMUM_MINUTES,
        "oiAlignmentDecayMinutes": 15.0,
    },
}

SHADOW_SCORE_COMPONENT_WEIGHTS = {
    "opportunity": {
        "normalizedMomentum": 20,
        "futuresRvol": 20,
        "breakoutRvol": 10,
        "liquidity": 10,
        "openInterestMovement": 15,
        "takerParticipation": 10,
        "cvdParticipation": 15,
    },
    "setupQuality": {
        "breakoutHolding": 10,
        "breakoutFreshness": 15,
        "trendAlignment": 15,
        "spotConfirmation": 15,
        "positioningCoherence": 15,
        "initialBreakoutHolding": 10,
        "latestAttemptHolding": 10,
        "attemptStructure": 5,
        "retestQuality": 5,
    },
    "risk": {
        "emaDistance": 18,
        "breakoutExtension": 15,
        "fundingCrowding": 15,
        "positioningRisk": 12,
        "liquidityRisk": 10,
        "spotLeverageRisk": 8,
        "excessVolatilityRisk": 10,
        "buyerAbsorptionRisk": 7,
        "leverageOnlyMove": 5,
    },
    "confidence": {
        "dataQuality": 20,
        "oiAvailability": 15,
        "fundingAvailability": 15,
        "spotAvailability": 10,
        "spotDataQuality": 15,
        "timeAlignment": 15,
        "oiWindowAlignment": 10,
    },
}
SHADOW_SCORE_FEATURE_USAGE = {
    "opportunity": {
        "normalizedMomentum": "normalizedMove1h",
        "futuresRvol": "relativeVolume15m",
        "breakoutRvol": "breakoutCandleRvol15m",
        "liquidity": "quoteVolume24h",
        "openInterestMovement": "openInterestChange1hPct",
        "takerParticipation": "takerBuyShare1hPct",
        "cvdParticipation": "cvdDeltaRatio1hPct",
    },
    "setupQuality": {
        "breakoutHolding": "breakoutHolding",
        "breakoutFreshness": "breakoutFreshness",
        "trendAlignment": "trend1h",
        "spotConfirmation": "spotConfirmation",
        "positioningCoherence": "positioningScenario",
        "initialBreakoutHolding": "initialSetupHolding",
        "latestAttemptHolding": "latestBreakoutAttemptHolding",
        "attemptStructure": "breakoutAttemptCount",
        "retestQuality": "retestCount",
    },
    "risk": {
        "emaDistance": "emaDistanceAtr",
        "breakoutExtension": "breakoutExtensionAtr",
        "fundingCrowding": "fundingRatePct",
        "positioningRisk": "positioningScenario",
        "liquidityRisk": "quoteVolume24h",
        "spotLeverageRisk": "spotConfirmation",
        "excessVolatilityRisk": "excessVolatilityRisk",
        "buyerAbsorptionRisk": "buyerAbsorptionRisk",
        "leverageOnlyMove": "leverageOnlyMove",
    },
    "confidence": {
        "dataQuality": "dataQuality",
        "oiAvailability": "oiDataAvailable",
        "fundingAvailability": "fundingDataAvailable",
        "spotAvailability": "spotDataAvailable",
        "spotDataQuality": "spotDataQuality",
        "timeAlignment": "timeAlignmentAvailable",
        "oiWindowAlignment": "openInterestWindowMinutes",
    },
}

THREAD_LOCAL = threading.local()
KLINE_SEMAPHORE = threading.BoundedSemaphore(KLINE_CONCURRENCY)
FUNDING_SEMAPHORE = threading.BoundedSemaphore(FUNDING_CONCURRENCY)
OI_SEMAPHORE = threading.BoundedSemaphore(OI_CONCURRENCY)
SPOT_SEMAPHORE = threading.BoundedSemaphore(SPOT_CONCURRENCY)
REQUEST_COUNT_FIELDS = (
    "historicalTickerRequestCount", "futures15mRequestCount",
    "futures5mRequestCount", "futures1mRequestCount",
    "fundingRequestCount", "openInterestRequestCount",
    "spotKlineRequestCount", "outcomeRequestCount", "retryCount",
    "rateLimitCount",
)
ACTIVE_REQUEST_METRICS = None
ACTIVE_RATE_LIMIT_TELEMETRY = None
ACTIVE_ENDPOINT_LIMITERS = None
ACTIVE_REQUEST_CANCELLATION_TOKEN = None
ACTIVE_PARALLEL_PROFILE_NAME = "P0"
DISCOVERED_FUTURES_WEIGHT_LIMIT_1M = None
ACTIVE_SNAPSHOT_OUTCOME_RECORDS = None
ACTIVE_EVALUATION_CANDLE_CACHE = None
ACTIVE_HISTORICAL_CANDLE_CACHE = None


class RequestMetrics:
    def __init__(self):
        self._lock = threading.Lock()
        self._counts = {field: 0 for field in REQUEST_COUNT_FIELDS}

    def increment(self, field, amount=1):
        with self._lock:
            self._counts[field] += amount

    def restore(self, counts):
        """Seed cumulative counters from a durable checkpoint."""
        if not counts:
            return
        with self._lock:
            for field in REQUEST_COUNT_FIELDS:
                value = counts.get(field)
                if value is None:
                    continue
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError(f"Geçersiz request counter: {field}={value!r}")
                normalized = int(value)
                if normalized < 0 or normalized != value:
                    raise ValueError(f"Geçersiz request counter: {field}={value!r}")
                self._counts[field] = normalized

    def snapshot(self):
        with self._lock:
            return dict(self._counts)

    @staticmethod
    def difference(after, before):
        return {field: after.get(field, 0) - before.get(field, 0)
                for field in REQUEST_COUNT_FIELDS}


@dataclass
class PostEntryRequestScopeState:
    metrics: RequestMetrics
    telemetry: RateLimitTelemetry | None
    cancellation_token: PostEntryCancellationToken | None
    quota_summary: dict | None = None
    checkpoint_callback: object | None = None

    def snapshot(self):
        return self.metrics.snapshot()

    def checkpoint(self):
        if self.checkpoint_callback is None:
            return self.quota_summary
        return self.checkpoint_callback()


@dataclass(frozen=True)
class HistoricalWorkerConfig:
    ticker_workers: int = HISTORICAL_TICKER_WORKERS
    funding_workers: int = FUNDING_WORKERS
    analysis_workers: int = DETAILED_ANALYSIS_WORKERS

    def to_dict(self):
        return {
            "tickerWorkers": self.ticker_workers,
            "fundingWorkers": self.funding_workers,
            "analysisWorkers": self.analysis_workers,
        }


def parallel_config_from_worker_config(worker_config=None, profile_name="P0"):
    """Resolve Stage-20 workers while keeping the legacy worker CLI compatible."""
    base = profile_config(profile_name)
    if worker_config is None:
        return base
    return ParallelExecutionConfig(
        profile_name="CUSTOM",
        ticker_workers=worker_config.ticker_workers,
        phase1_workers=worker_config.analysis_workers,
        funding_workers=worker_config.funding_workers,
        phase2_workers=worker_config.analysis_workers,
        outcome_workers=base.outcome_workers,
        tp_sl_workers=base.tp_sl_workers,
        kline_concurrency=base.kline_concurrency,
        funding_concurrency=base.funding_concurrency,
        oi_concurrency=base.oi_concurrency,
        spot_concurrency=base.spot_concurrency,
        outcome_kline_concurrency=base.outcome_kline_concurrency,
        post_entry_workers=base.post_entry_workers,
    )


def parallel_config_with_post_entry_workers(config, post_entry_workers=None):
    if post_entry_workers is None:
        return config
    if (
        isinstance(post_entry_workers, bool)
        or not isinstance(post_entry_workers, int)
        or not 1 <= post_entry_workers <= MAX_POST_ENTRY_WORKERS
    ):
        raise ValueError(
            "--post-entry-workers 1 ile "
            f"{MAX_POST_ENTRY_WORKERS} arasında bir integer olmalıdır."
        )
    return replace(config, post_entry_workers=post_entry_workers)


POST_ENTRY_WORKERS_SOURCE_PROFILE = "PROFILE_DEFAULT"
POST_ENTRY_WORKERS_SOURCE_CLI = "CLI_OVERRIDE"
POST_ENTRY_WORKERS_SOURCE_RESUMED = "RESUMED_METADATA"


def resolve_resumed_post_entry_workers(previous_metadata, explicit_workers=None):
    """Resolve worker count without changing an in-progress run's setting."""
    if explicit_workers is not None:
        parallel_config_with_post_entry_workers(
            profile_config("P0"), explicit_workers
        )
        return explicit_workers, POST_ENTRY_WORKERS_SOURCE_CLI
    previous_parallel = previous_metadata.get("parallelExecution") or {}
    previous_workers = previous_parallel.get("postEntryWorkers")
    if previous_workers is None:
        previous_workers = previous_metadata.get("postEntryWorkers")
    if previous_workers is None:
        return None, POST_ENTRY_WORKERS_SOURCE_PROFILE
    parallel_config_with_post_entry_workers(profile_config("P0"), previous_workers)
    previous_source = (
        previous_parallel.get("postEntryWorkersSource")
        or previous_metadata.get("postEntryWorkersSource")
    )
    return (
        previous_workers,
        previous_source or POST_ENTRY_WORKERS_SOURCE_RESUMED,
    )


def historical_worker_config_from_parallel(config):
    return HistoricalWorkerConfig(
        ticker_workers=config.ticker_workers,
        funding_workers=config.funding_workers,
        analysis_workers=config.phase2_workers,
    )


class ThreadSafeEvaluationCandleCache:
    """Run-local per-symbol candle cache safe for outcome/TP-SL workers."""

    def __init__(self):
        self._lock = threading.RLock()
        self._data = {}
        self._symbol_locks = {}

    def symbol_lock(self, symbol):
        with self._lock:
            return self._symbol_locks.setdefault(symbol, threading.Lock())

    def get(self, symbol):
        with self._lock:
            value = self._data.get(symbol)
            return copy.deepcopy(value) if value is not None else None

    def set(self, symbol, value):
        with self._lock:
            self._data[symbol] = copy.deepcopy(value)


# These sections are independently versioned additive sidecars.  They remain
# visible in ``build_model_config`` and their own manifest hashes remain in
# model metadata, but they must not rewrite the frozen legacy scanner config
# identity.  New sections are deliberately not excluded unless explicitly
# reviewed and added here.
LEGACY_CONFIG_HASH_ADDITIVE_SECTION_ALLOWLIST = frozenset({
    "canonicalCandidateObservation",
    "prod4LongEntryPolicy",
    "roleLifecycleKernel",
    "rolePolicy",
})


# The scanner keeps one immutable canonical candidate and attaches the new
# LONG-only policy/research contracts additively.  These exact top-level fields
# are the only result fields excluded by the legacy Stage-2 parity projection.
# They are not deleted from production output.
LEGACY_PARITY_ADDITIVE_RESULT_FIELD_ALLOWLIST = frozenset({
    "analysisTimeMs",
    "candidateObservationId",
    "candidateObservationEvidenceEligible",
    "candidateObservationTimeMs",
    "candidateObservationTimeSource",
    "candidateObservationVersion",
    "candidateVisibility",
    "currentPriceObservedAtMs",
    "effectiveSignalStatus",
    "isolationInvariants",
    "last30mPct",
    "longEligibility",
    "longSuppressionContext",
    "marketEpisodeId",
    "marketEpisodeIdentitySource",
    "marketEpisodeSignalPrice",
    "marketEpisodeSignalTimeMs",
    "marketStructureRolePolicy",
    "momentum1h30mAgoPct",
    "momentum1hNowPct",
    "rolling1hMomentumDelta30mPctPoints",
    "nonOverlapping30mAccelerationPctPoints",
    "priceChange45mPct",
    "prior30mPct",
    "prod4Evaluation",
    "prod4FeatureContext",
    "rawSignalStatus",
    "recoveryFromRecentLowAtr",
    "reverseShortEligibility",
    "spotToFuturesRvolRatio",
})
LEGACY_PARITY_ADDITIVE_SUMMARY_FIELD_ALLOWLIST = frozenset({
    "longEligibleSymbols",
    "longSuppressedSymbols",
})
LEGACY_PARITY_ADDITIVE_OUTPUT_FIELD_ALLOWLIST = frozenset({"views"})


def build_model_config():
    """Return settings that change decisions, outcomes, or versioned shadow artifacts."""
    return {
        "candidateEligibilityVersion": CANDIDATE_ELIGIBILITY_VERSION,
        "canonicalCandidateObservation": {
            "version": CANDIDATE_OBSERVATION_VERSION,
            "marketEpisodeIdentity": "CANONICAL_BASE_LIFECYCLE_SIGNAL_ID",
            "postEntrySource": "CANONICAL_BASE_LIFECYCLE",
            "reverseShortFork": "BEFORE_LONG_ENTRY_POLICIES",
        },
        "prod4LongEntryPolicy": {
            "manifestVersion": PROD_4_FILTER_MANIFEST_VERSION,
            "manifestHash": PROD_4_FILTER_MANIFEST_HASH,
            "consumerScope": "LONG_ENTRY_ONLY",
            "enforcementSwitchVersion": PROD_4_ENFORCEMENT_SWITCH_VERSION,
            "enforcementEnabled": PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED,
            "longEligibilityVersion": LONG_ELIGIBILITY_VERSION,
            "longLifecycleVersion": LONG_LIFECYCLE_VERSION,
            "viewsContractVersion": LONG_ENTRY_VIEWS_VERSION,
            "viewsManifestHash": LONG_ENTRY_VIEWS_MANIFEST_HASH,
            "canonicalCandidateDeletionAllowed": False,
            "postEntrySuppressionAllowed": False,
            "reverseShortSuppressionAllowed": False,
        },
        "roleLifecycleKernel": {
            "version": ROLE_LIFECYCLE_KERNEL_VERSION,
            "semanticManifestHash": (
                ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH
            ),
            "sharedBy": ["MARKET_STRUCTURE_RESEARCH", "ROLE_POLICY_OBSERVE"],
        },
        "rolePolicy": {
            "version": ROLE_POLICY_VERSION,
            "mode": ROLE_POLICY_MODE,
            "semanticManifestHash": ROLE_POLICY_OBSERVE_MANIFEST_HASH,
            "consumerScope": "LONG_ENTRY",
            "enforcementAllowed": False,
            "evidenceManifestVersion": ROLE_POLICY_EVIDENCE_MANIFEST_VERSION,
            "evidenceManifestHash": ROLE_POLICY_EVIDENCE_MANIFEST_HASH,
            "liveObserveArtifacts": {
                "episodes": "role_policy_live_episodes.json",
                "observations": "role_policy_live_observations.jsonl",
                "counterfactualOutcomes": (
                    "role_policy_live_counterfactual_outcomes.json"
                ),
                "validation": "role_policy_live_validation.json",
            },
        },
        "filters": {
            "minQuoteVolume24h": MIN_QUOTE_VOLUME_24H,
            "minPriceChange1hPct": MIN_PRICE_CHANGE_1H_PCT,
            "maxPriceChange1hPct": MAX_PRICE_CHANGE_1H_PCT,
            "minAtrPct1h": MIN_ATR_PCT_1H,
            "minRelativeVolume15m": MIN_RELATIVE_VOLUME_15M,
            "minNormalizedMoveAtr": MIN_NORMALIZED_MOVE_ATR,
        },
        "legacyScore": {
            "liquidityBands": [[25_000_000, 4], [100_000_000, 7], [None, 10]],
            "normalizedMoveBands": [[1.5, 10], [2.5, 20], [3.5, 12], [None, 5]],
            "futuresRvolBands": [[2.5, 8], [3.0, 12], [5.0, 16], [None, 20]],
            "breakoutScores": {
                "FRESH_BREAKOUT": 15, "RECENT_BREAKOUT": 12,
                "LATE_BREAKOUT_2": 8, "LATE_BREAKOUT_3": 4,
                "STALE_BREAKOUT": 0,
            },
            "trendScore": {"priceAboveRisingEma20": 3, "ema20AboveEma50": 2},
            "spotRvolBands": [[1.0, 0], [1.5, 1], [2.5, 3], [None, 5]],
            "positioning": {
                "newPositionOiPct": NEW_POSITION_OI_THRESHOLD_PCT,
                "shortCoveringOiPct": SHORT_COVERING_OI_THRESHOLD_PCT,
                "negativeFundingPct": NEGATIVE_FUNDING_THRESHOLD_PCT,
                "mildPositiveFundingPct": MILD_POSITIVE_FUNDING_THRESHOLD_PCT,
                "extremePositiveFundingPct": EXTREME_POSITIVE_FUNDING_THRESHOLD_PCT,
                "strongTakerBuySharePct": 52,
                "weakTakerBuySharePct": 48,
                "scores": {
                    "SHORT_SQUEEZE_SETUP": 20,
                    "SHORT_PRESSURE_ABSORBED": 17,
                    "FRESH_LONG_MOMENTUM": 18,
                    "MOMENTUM_FUNDING_UNAVAILABLE": 10,
                    "SHORT_COVERING_IN_PROGRESS": 6,
                    "WEAK_PARTICIPATION": 0,
                    "MIXED_POSITIONING": 0,
                },
                "weakParticipationRiskModifier": -5,
            },
            "fundingModifiers": {
                "extremePositive": -10, "mildPositive": -3,
                "negativeOrNeutral": 0,
            },
            "scoreClamp": [0, 100],
        },
        "confirmedRules": {
            "minimumScore": 70,
            "minimumPriceChange1hPct": CONFIRMED_MIN_PRICE_CHANGE_1H_PCT,
            "minimumRelativeVolume15m": CONFIRMED_MIN_RELATIVE_VOLUME_15M,
            "minimumNormalizedMoveAtr": CONFIRMED_MIN_NORMALIZED_MOVE_ATR,
            "positioningScenarios": sorted({
                "FRESH_LONG_MOMENTUM", "SHORT_SQUEEZE_SETUP",
                "SHORT_PRESSURE_ABSORBED",
            }),
            "freshness": sorted({"FRESH_BREAKOUT", "RECENT_BREAKOUT"}),
            "strongSpotAlternative": True,
            "blockers": sorted({
                "OVEREXTENDED_MOVE", "OVEREXTENDED_FROM_BREAKOUT",
                "BUYER_ABSORPTION_RISK", "OVEREXTENDED_FROM_MEAN",
                "LONG_CROWDING", "FAILED_BREAKOUT", "DATA_INCOMPLETE",
            }),
        },
        "breakout": {
            "resistanceLookbackCandles": BREAKOUT_RESISTANCE_LOOKBACK_CANDLES,
            "eventSearchCandles": BREAKOUT_EVENT_SEARCH_CANDLES,
            "attemptStatuses": [BREAKOUT_ATTEMPT_HOLDING, BREAKOUT_ATTEMPT_FAILED],
            "attemptIdVersion": "open-time-level-v1",
            "observationWindowCandles": BREAKOUT_OBSERVATION_WINDOW_CANDLES,
            "observationCursorVersion": "close-time-v1",
            "trackingQualityValues": [
                BREAKOUT_TRACKING_COMPLETE,
                BREAKOUT_TRACKING_GAP,
                BREAKOUT_TRACKING_UNKNOWN_LEGACY,
            ],
            "retestDefinition": "low-at-or-below-level-and-close-above-before-failure",
            "freshBars": 0,
            "recentBars": 1,
            "lateBars": [2, 3],
            "staleAfterBars": 3,
        },
        "indicatorParameters": {
            "atrPeriod1h": 14, "emaFastPeriod1h": 20,
            "emaSlowPeriod1h": 50, "rvolLookback15m": 20,
        },
        "dataWindows": {
            "minimumClosed15mCandles": MINIMUM_CLOSED_15M_CANDLES,
            "priceChangeWindowCandles": PRICE_CHANGE_WINDOW_CANDLES,
            "minimumHourlyCandles": MINIMUM_HOURLY_CANDLES,
            "historicalHourlyFetchLimit": HISTORICAL_HOURLY_FETCH_LIMIT,
            "historicalVolumeWindowHours": HISTORICAL_VOLUME_WINDOW_HOURS,
            "openInterestSampleCount": OI_SAMPLE_COUNT,
            "openInterestWindowMinimumMinutes": OI_WINDOW_MINIMUM_MINUTES,
            "openInterestWindowMaximumMinutes": OI_WINDOW_MAXIMUM_MINUTES,
            "spotRvolLookbackCandles": SPOT_RVOL_LOOKBACK_CANDLES,
        },
        "riskRules": {
            "overextendedMoveAtr": EXCESS_VOLATILITY_NORMALIZED_MOVE_ATR,
            "overextendedFromMeanAtr": 2.0,
            "breakoutExtensionBandsAtr": [0.25, 0.75, 1.25],
            "leverageOnlyFuturesRvol": LEVERAGE_ONLY_MIN_FUTURES_RVOL,
            "leverageOnlyMaximumSpotRvol": LEVERAGE_ONLY_MAXIMUM_SPOT_RVOL,
            "buyerAbsorption": {
                "minimumTakerBuySharePct": BUYER_ABSORPTION_MINIMUM_TAKER_BUY_SHARE_PCT,
                "minimumUpperWickRatio": BUYER_ABSORPTION_MINIMUM_UPPER_WICK_RATIO,
                "maximumCloseLocation": BUYER_ABSORPTION_MAXIMUM_CLOSE_LOCATION,
            },
            "sellerAbsorption": {
                "maximumTakerBuySharePct": 45,
                "minimumCloseLocation": 0.70,
                "minimumLowerWickRatio": 0.20,
                "minimumOiChangePct": 5,
            },
        },
        "shadowScores": {
            "version": SHADOW_SCORE_VERSION,
            "riskDirection": "0_LOW_100_HIGH",
            "componentWeights": copy.deepcopy(SHADOW_SCORE_COMPONENT_WEIGHTS),
            "featureUsage": copy.deepcopy(SHADOW_SCORE_FEATURE_USAGE),
            "transforms": copy.deepcopy(SHADOW_SCORE_TRANSFORMS),
            "partialPolicy": "raw_snapshot_scores_lifecycle_latest_preserved",
        },
        "opportunityClassification": {
            "version": OPPORTUNITY_CLASSIFICATION_VERSION,
            "primaryTypes": list(OPPORTUNITY_PRIMARY_TYPES),
            "priority": list(OPPORTUNITY_TYPE_PRIORITY),
            "tags": list(OPPORTUNITY_TAG_NAMES),
            "rules": copy.deepcopy(OPPORTUNITY_CLASSIFICATION_RULES),
            "decisionImpact": "SHADOW_ONLY",
            "partialPolicy": "raw_snapshot_classification_lifecycle_latest_preserved",
        },
        "marketPhase": {
            "version": MARKET_PHASE_VERSION,
            "phases": list(MARKET_PHASES),
            "transitions": {key: list(value) for key, value in MARKET_PHASE_TRANSITIONS.items()},
            "confirmationSteps": copy.deepcopy(PHASE_CONFIRMATION_STEPS),
            "inferenceRules": copy.deepcopy(MARKET_PHASE_INFERENCE_RULES),
            "reasonCodePolicy": copy.deepcopy(MARKET_PHASE_REASON_CODE_POLICY),
            "decisionImpact": "SHADOW_ONLY",
            "partialPolicy": "candidate_visible_lifecycle_phase_and_pending_preserved",
        },
        "snapshotOutcomes": {
            "version": SNAPSHOT_OUTCOME_VERSION,
            "readableLegacyVersions": [SNAPSHOT_OUTCOME_LEGACY_VERSION],
            "supportedContractVersions": sorted(
                SUPPORTED_SNAPSHOT_OUTCOME_VERSIONS
            ),
            "runContractVersionPolicy": "NEW_CURRENT_RESUME_PRESERVE",
            "automaticMigration": False,
            "serializationPolicy": {
                SNAPSHOT_OUTCOME_LEGACY_VERSION: "LEGACY_V1_CONTRACT",
                SNAPSHOT_OUTCOME_VERSION: "PREDICTION_LIFECYCLE_SPLIT",
            },
            "snapshotIdVersion": "model-symbol-effective-time-v1",
            "referencePriceBasis": SNAPSHOT_REFERENCE_PRICE_BASIS,
            "tradingDayBasis": SNAPSHOT_TRADING_DAY_BASIS,
            "featureFields": list(SNAPSHOT_OUTCOME_FEATURE_FIELDS),
            "predictionFields": list(SNAPSHOT_OUTCOME_PREDICTION_FIELDS),
            "lifecycleContextFields": list(
                SNAPSHOT_OUTCOME_LIFECYCLE_CONTEXT_FIELDS
            ),
            "stateSourcePolicy": {
                "topLevelLegacyScoreAndScores": "RAW_PREDICTION",
                "topLevelOpportunityType": "RAW_PREDICTION",
                "topLevelMarketPhaseCandidate": "RAW_PREDICTION",
                "topLevelMarketPhase": "EFFECTIVE_LIFECYCLE",
                "features": "RAW_MODEL_INPUTS_ONLY",
            },
            "horizonsMinutes": dict(OUTCOME_HORIZONS_MINUTES),
            "excursionHorizonsMinutes": dict(OUTCOME_EXCURSION_HORIZONS_MINUTES),
            "artifact": "snapshot_outcomes.jsonl",
            "decisionImpact": "MEASUREMENT_ONLY",
        },
        "tpSlSimulations": {
            "version": TP_SL_SIMULATION_VERSION,
            "entryModelVersion": TP_SL_ENTRY_MODEL_VERSION,
            "costModelVersion": TP_SL_COST_MODEL_VERSION,
            "entryModels": list(TP_SL_ENTRY_MODELS),
            "scenarios": scenario_matrix(),
            "ambiguousPolicies": list(TP_SL_AMBIGUOUS_POLICIES),
            "defaultAmbiguousPolicy": TP_SL_DEFAULT_AMBIGUOUS_POLICY,
            "candleIntervalMinutes": FIFTEEN_MINUTES_MS // 60_000,
            "timeStopEvaluation": "CANDLE_CLOSE",
            "fillPolicy": "TARGET_LEVEL",
            "resultBasis": TP_SL_RESULT_BASIS,
            "feesIncluded": False,
            "slippageIncluded": False,
            "fundingCostIncluded": False,
            "artifacts": {
                "lifecycle": TP_SL_LIFECYCLE_ARTIFACT,
                "snapshot": TP_SL_SNAPSHOT_ARTIFACT,
                "summary": TP_SL_SUMMARY_ARTIFACT,
            },
            "decisionImpact": "MEASUREMENT_ONLY",
        },
        "marketStructure": {
            "integrationVersion": MARKET_STRUCTURE_INTEGRATION_VERSION,
            "engineVersion": MARKET_STRUCTURE_ENGINE_VERSION,
            "schemaVersion": MARKET_STRUCTURE_SCHEMA_VERSION,
            "projectionVersion": MARKET_STRUCTURE_PROJECTION_VERSION,
            "configHash": MARKET_STRUCTURE_CONFIG.config_hash(),
            "config": MARKET_STRUCTURE_CONFIG.to_dict(),
            "fetchLimitPerTimeframe": MARKET_STRUCTURE_FETCH_LIMIT,
            "requiredHistoryBars": {
                "15m": MARKET_STRUCTURE_CONFIG.timeframe_15m.required_history_bars,
                "1h": MARKET_STRUCTURE_CONFIG.timeframe_1h.required_history_bars,
            },
            "decisionImpact": MARKET_STRUCTURE_DECISION_IMPACT,
            "failurePolicy": "CANDIDATE_PRESERVED_SHADOW_UNAVAILABLE",
        },
        "outcomeHorizonsMinutes": dict(OUTCOME_HORIZONS_MINUTES),
        "outcomeExcursionHorizonsMinutes": dict(OUTCOME_EXCURSION_HORIZONS_MINUTES),
        "continuityGraceSteps": BATCH_CONTINUITY_GRACE_STEPS,
    }


def build_legacy_config_hash_projection(config=None):
    """Return the frozen legacy decision-config projection.

    Approved additive policy/research sections carry independent manifest
    hashes and therefore do not change the pre-existing scanner config hash.
    The projection preserves the order and values of every legacy section and
    never mutates a caller-provided config.
    """

    source = build_model_config() if config is None else config
    return {
        key: copy.deepcopy(value)
        for key, value in source.items()
        if key not in LEGACY_CONFIG_HASH_ADDITIVE_SECTION_ALLOWLIST
    }


def build_config_hash(config=None):
    canonical = json.dumps(
        build_legacy_config_hash_projection(config),
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@functools.lru_cache(maxsize=1)
def get_code_commit_sha():
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=BASE_DIR,
            capture_output=True, text=True, timeout=2, check=True,
        )
        value = result.stdout.strip()
        return value if len(value) == 40 else None
    except (OSError, subprocess.SubprocessError):
        return None


@functools.lru_cache(maxsize=1)
def get_working_tree_dirty():
    """Capture the git dirty state; return None when git lineage is unavailable."""
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=normal"],
            cwd=BASE_DIR, capture_output=True, text=True, timeout=2, check=True,
        )
        return bool(result.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return None


@functools.lru_cache(maxsize=1)
def get_code_source_hash():
    """Hash executable Python sources when git commit lineage is unavailable."""
    digest = hashlib.sha256()
    excluded_parts = {
        ".git", ".venv", "venv", "__pycache__", "backtest_runs",
        "historical_series_cache", "releases", "deliverables",
    }
    for path in sorted(BASE_DIR.rglob("*.py")):
        if any(part in excluded_parts for part in path.parts):
            continue
        relative = path.relative_to(BASE_DIR).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        payload = path.read_bytes()
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.hexdigest()


def build_model_metadata():
    return {
        "schemaVersion": SCHEMA_VERSION,
        "modelVersion": MODEL_VERSION,
        "candidateEligibilityVersion": CANDIDATE_ELIGIBILITY_VERSION,
        "candidateObservationVersion": CANDIDATE_OBSERVATION_VERSION,
        "prod4ManifestVersion": PROD_4_FILTER_MANIFEST_VERSION,
        "prod4ManifestHash": PROD_4_FILTER_MANIFEST_HASH,
        "prod4EnforcementSwitchVersion": PROD_4_ENFORCEMENT_SWITCH_VERSION,
        "prod4EnforcementEnabled": PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED,
        "longEligibilityVersion": LONG_ELIGIBILITY_VERSION,
        "longLifecycleVersion": LONG_LIFECYCLE_VERSION,
        "longEntryViewsVersion": LONG_ENTRY_VIEWS_VERSION,
        "longEntryViewsManifestHash": LONG_ENTRY_VIEWS_MANIFEST_HASH,
        "roleLifecycleKernelVersion": ROLE_LIFECYCLE_KERNEL_VERSION,
        "roleLifecycleKernelSemanticManifestHash": (
            ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH
        ),
        "roleEpisodeOriginVersion": ROLE_EPISODE_ORIGIN_VERSION,
        "roleEpisodeOriginSemanticManifestHash": (
            ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH
        ),
        "geometricSupportSelectorVersion": (
            GEOMETRIC_SUPPORT_SELECTOR_VERSION
        ),
        "geometricSupportSelectorSemanticManifestHash": (
            GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH
        ),
        "rolePolicyVersion": ROLE_POLICY_VERSION,
        "rolePolicyMode": ROLE_POLICY_MODE,
        "rolePolicySemanticManifestHash": ROLE_POLICY_OBSERVE_MANIFEST_HASH,
        "rolePolicyEvidenceManifestVersion": (
            ROLE_POLICY_EVIDENCE_MANIFEST_VERSION
        ),
        "rolePolicyEvidenceManifestHash": ROLE_POLICY_EVIDENCE_MANIFEST_HASH,
        "decisionMode": DECISION_MODE,
        "legacyScoreVersion": LEGACY_SCORE_VERSION,
        "shadowScoreVersion": SHADOW_SCORE_VERSION,
        "opportunityClassificationVersion": OPPORTUNITY_CLASSIFICATION_VERSION,
        "marketPhaseVersion": MARKET_PHASE_VERSION,
        "snapshotOutcomeVersion": SNAPSHOT_OUTCOME_VERSION,
        "tpSlSimulationVersion": TP_SL_SIMULATION_VERSION,
        "marketStructureIntegrationVersion": MARKET_STRUCTURE_INTEGRATION_VERSION,
        "marketStructureEngineVersion": MARKET_STRUCTURE_ENGINE_VERSION,
        "marketStructureSchemaVersion": MARKET_STRUCTURE_SCHEMA_VERSION,
        "marketStructureConfigHash": MARKET_STRUCTURE_CONFIG.config_hash(),
        "marketStructureResearchVersion": MARKET_STRUCTURE_RESEARCH_VERSION,
        "marketStructureResearchSemanticManifestHash": (
            MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH
        ),
        "marketStructureResearchConfigHash": (
            MARKET_STRUCTURE_RESEARCH_CONFIG.config_hash()
        ),
        "marketStructureResearchFeatureFlags": {
            "HISTORICAL_STRUCTURE_CONTEXT_ENABLED": (
                MARKET_STRUCTURE_RESEARCH_CONFIG.historical_structure_context_enabled
            ),
            "MACRO_STRUCTURE_MEMORY_ENABLED": (
                MARKET_STRUCTURE_RESEARCH_CONFIG.macro_structure_memory_enabled
            ),
            "ROLE_LIFECYCLE_RESEARCH_ENABLED": (
                MARKET_STRUCTURE_RESEARCH_CONFIG.role_lifecycle_research_enabled
            ),
            "SHADOW_DIRECTIONAL_V2_ENABLED": (
                MARKET_STRUCTURE_RESEARCH_CONFIG.shadow_directional_v2_enabled
            ),
            "HISTORICAL_LEVEL_REGISTRY_ENABLED": (
                MARKET_STRUCTURE_RESEARCH_CONFIG.historical_level_registry_enabled
            ),
        },
        "historicalContextVersion": HISTORICAL_CONTEXT_VERSION,
        "historicalLevelRegistryVersion": HISTORICAL_LEVEL_REGISTRY_VERSION,
        "historicalLevelRegistrySemanticManifestHash": (
            HISTORICAL_LEVEL_REGISTRY_SEMANTIC_MANIFEST_HASH
        ),
        "roleEpisodeOriginVersion": ROLE_EPISODE_ORIGIN_VERSION,
        "roleEpisodeOriginSemanticManifestHash": (
            ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH
        ),
        "geometricSupportSelectorVersion": (
            GEOMETRIC_SUPPORT_SELECTOR_VERSION
        ),
        "geometricSupportSelectorSemanticManifestHash": (
            GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH
        ),
        "macroStructureMemoryVersion": MACRO_STRUCTURE_MEMORY_VERSION,
        "roleLifecycleVersion": ROLE_LIFECYCLE_VERSION,
        "recentStructureLookbackDays": (
            MARKET_STRUCTURE_RESEARCH_CONFIG.recent_structure_lookback_days
        ),
        "macro1hMaxLookbackDays": (
            MARKET_STRUCTURE_RESEARCH_CONFIG.macro_1h_max_lookback_days
        ),
        "historicalLevelRegistry1hLookbackDays": (
            MARKET_STRUCTURE_RESEARCH_CONFIG
            .historical_level_registry_1h_lookback_days
        ),
        "macro4hHistoryPolicy": (
            MARKET_STRUCTURE_RESEARCH_CONFIG.macro_4h_history_policy
        ),
        "historicalMinCoverageDays": (
            MARKET_STRUCTURE_RESEARCH_CONFIG.historical_min_coverage_days
        ),
        "macroQualificationVersion": MACRO_QUALIFICATION_VERSION,
        "configHash": build_config_hash(),
        "codeCommitSha": get_code_commit_sha(),
        "workingTreeDirty": get_working_tree_dirty(),
        "codeSourceHash": get_code_source_hash(),
        "codeLineageStatus": (
            "GIT_COMMIT_CAPTURED" if get_code_commit_sha() is not None
            else "CONTENT_HASH_ONLY"
        ),
        "featureContractVersion": FEATURE_SNAPSHOT_CORE_VERSION,
    }


def build_model_metadata_ref(metadata=None, snapshot_outcome_version=None):
    metadata = metadata or build_model_metadata()
    reference = {
        key: metadata.get(key)
        for key in (
            "schemaVersion", "modelVersion", "candidateEligibilityVersion",
            "candidateObservationVersion", "prod4ManifestVersion",
            "prod4ManifestHash", "prod4EnforcementSwitchVersion",
            "prod4EnforcementEnabled", "longEligibilityVersion",
            "longLifecycleVersion", "longEntryViewsVersion",
            "longEntryViewsManifestHash",
            "roleLifecycleKernelVersion",
            "roleLifecycleKernelSemanticManifestHash",
            "rolePolicyVersion", "rolePolicyMode",
            "rolePolicySemanticManifestHash",
            "rolePolicyEvidenceManifestVersion",
            "rolePolicyEvidenceManifestHash",
            "decisionMode", "legacyScoreVersion",
            "shadowScoreVersion", "opportunityClassificationVersion",
            "marketPhaseVersion", "snapshotOutcomeVersion",
            "marketStructureIntegrationVersion", "marketStructureEngineVersion",
            "marketStructureSchemaVersion", "marketStructureConfigHash", "configHash",
        )
    }
    if metadata.get("tpSlSimulationVersion") is not None:
        reference["tpSlSimulationVersion"] = metadata.get(
            "tpSlSimulationVersion"
        )
    if snapshot_outcome_version is not None:
        reference["snapshotOutcomeVersion"] = validate_snapshot_outcome_version(
            snapshot_outcome_version
        )
    return reference


_INITIAL_SNAPSHOT_ADDITIVE_METADATA_FAMILIES = {
    "candidateObservation": {
        "candidateObservationVersion",
    },
    "prod4": {
        "prod4ManifestVersion", "prod4ManifestHash",
        "prod4EnforcementSwitchVersion", "prod4EnforcementEnabled",
    },
    "longBranch": {
        "longEligibilityVersion", "longLifecycleVersion",
        "longEntryViewsVersion", "longEntryViewsManifestHash",
    },
    "roleLifecycleKernel": {
        "roleLifecycleKernelVersion",
        "roleLifecycleKernelSemanticManifestHash",
    },
    "rolePolicy": {
        "rolePolicyVersion", "rolePolicyMode",
        "rolePolicySemanticManifestHash",
        "rolePolicyEvidenceManifestVersion", "rolePolicyEvidenceManifestHash",
    },
}


def build_initial_snapshot_model_metadata_ref(item, metadata_ref=None):
    """Return a bounded ref containing identities relevant to this snapshot.

    Full Release-B identities remain in run metadata and in their dedicated
    artifacts/store headers.  Copying every identity into a sparse legacy
    market-structure snapshot adds unrelated state and can violate the frozen
    compact-snapshot boundary.  A family is therefore retained here only when
    the snapshot carries that family's sidecar or canonical observation.
    """

    reference = copy.deepcopy(metadata_ref or build_model_metadata_ref())
    family_present = {
        "candidateObservation": any(
            field in item for field in (
                "candidateObservationId", "candidateObservationTimeMs",
                "candidateObservationVersion", "marketEpisodeId",
            )
        ),
        "prod4": any(
            field in item for field in (
                "prod4FeatureContext", "prod4Evaluation", "longEligibility",
            )
        ),
        "longBranch": any(
            field in item for field in (
                "longEligibility", "longSuppressionContext",
                "candidateVisibility", "reverseShortEligibility",
                "isolationInvariants",
            )
        ),
        "roleLifecycleKernel": any(
            field in item for field in (
                "marketStructureRolePolicy", "marketStructureResearch",
            )
        ),
        "rolePolicy": "marketStructureRolePolicy" in item,
    }
    for family, fields in _INITIAL_SNAPSHOT_ADDITIVE_METADATA_FAMILIES.items():
        if family_present[family]:
            continue
        for field in fields:
            reference.pop(field, None)
    return reference


def additive_resume_identity_contract():
    """Return independently versioned identities excluded from legacy configHash."""

    return {
        "candidateObservationVersion": CANDIDATE_OBSERVATION_VERSION,
        "prod4ManifestVersion": PROD_4_FILTER_MANIFEST_VERSION,
        "prod4ManifestHash": PROD_4_FILTER_MANIFEST_HASH,
        "prod4EnforcementSwitchVersion": PROD_4_ENFORCEMENT_SWITCH_VERSION,
        "prod4EnforcementEnabled": PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED,
        "longEligibilityVersion": LONG_ELIGIBILITY_VERSION,
        "longLifecycleVersion": LONG_LIFECYCLE_VERSION,
        "longEntryViewsVersion": LONG_ENTRY_VIEWS_VERSION,
        "longEntryViewsManifestHash": LONG_ENTRY_VIEWS_MANIFEST_HASH,
        "roleLifecycleKernelVersion": ROLE_LIFECYCLE_KERNEL_VERSION,
        "roleLifecycleKernelSemanticManifestHash": (
            ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH
        ),
        "rolePolicyVersion": ROLE_POLICY_VERSION,
        "rolePolicyMode": ROLE_POLICY_MODE,
        "rolePolicySemanticManifestHash": ROLE_POLICY_OBSERVE_MANIFEST_HASH,
        "rolePolicyEvidenceManifestVersion": (
            ROLE_POLICY_EVIDENCE_MANIFEST_VERSION
        ),
        "rolePolicyEvidenceManifestHash": ROLE_POLICY_EVIDENCE_MANIFEST_HASH,
    }


def validate_additive_resume_identities(previous_model_metadata):
    """Reject mixed additive sidecar semantics before an in-place resume."""

    metadata = (
        previous_model_metadata
        if isinstance(previous_model_metadata, dict) else {}
    )
    for field, current_value in additive_resume_identity_contract().items():
        if field not in metadata or metadata.get(field) is None:
            raise ValueError(
                f"Resume additive identity metadata eksik: {field}."
            )
        if metadata.get(field) != current_value:
            raise ValueError(
                f"Resume additive identity uyuşmuyor: {field}."
            )


def normalize_artifact_model_metadata(artifact):
    """Normalize legacy data in memory without mutating the input or its file."""
    normalized = copy.deepcopy(artifact)
    if "modelMetadata" in normalized or "modelMetadataRef" in normalized:
        return normalized
    normalized.setdefault("modelMetadata", {
        "schemaVersion": LEGACY_SCHEMA_VERSION,
        "modelVersion": UNKNOWN_LEGACY_MODEL_VERSION,
    })
    return normalized


def feature_ownership_report(definitions=None, required_features=None):
    definitions = FEATURE_DEFINITIONS if definitions is None else definitions
    required = MODEL_INPUT_FEATURES if required_features is None else set(required_features)
    known = set(definitions)
    missing = sorted(required - known)
    unknown = sorted(known - required)
    errors = []
    for feature, definition in definitions.items():
        owner = definition.get("owner")
        secondary = definition.get("secondaryOwners", [])
        owners = [owner, *secondary]
        if any(candidate not in ALLOWED_FEATURE_OWNERS for candidate in owners):
            errors.append(f"{feature}: geçersiz veya eksik primary owner")
        if len(set(owners)) != len(owners):
            errors.append(f"{feature}: owner birden fazla kez tanımlanmış")
        if secondary and not (
            definition.get("sharedOwnershipReason")
            and definition.get("differentTransformations")
        ):
            errors.append(f"{feature}: izinsiz çift sahiplik")
        if "confidence" in owners and definition.get("source") != "data_quality":
            errors.append(f"{feature}: confidence yalnız veri güvenilirliği içerebilir")
    return {
        "valid": not missing and not errors,
        "missingFeatures": missing,
        "unknownFeatures": unknown,
        "errors": errors,
    }


def shadow_score_feature_usage_report(usage=None, definitions=None, weights=None):
    usage = SHADOW_SCORE_FEATURE_USAGE if usage is None else usage
    definitions = FEATURE_DEFINITIONS if definitions is None else definitions
    weights = SHADOW_SCORE_COMPONENT_WEIGHTS if weights is None else weights
    errors = []
    expected_scores = set(SHADOW_SCORE_NAMES)
    usage_scores = set(usage)
    weight_scores = set(weights)
    if usage_scores != expected_scores:
        missing = sorted(expected_scores - usage_scores)
        extra = sorted(usage_scores - expected_scores)
        errors.append(
            f"shadow feature usage score set farklı; missing={missing}, extra={extra}"
        )
    if weight_scores != expected_scores:
        missing = sorted(expected_scores - weight_scores)
        extra = sorted(weight_scores - expected_scores)
        errors.append(
            f"shadow component weights score set farklı; missing={missing}, extra={extra}"
        )
    for score_name in sorted(usage_scores | weight_scores):
        if score_name not in expected_scores:
            errors.append(f"{score_name}: bilinmeyen shadow score")
            continue
        components = usage.get(score_name, {})
        score_weights = weights.get(score_name, {})
        weight_components = set(score_weights)
        usage_components = set(components)
        if weight_components != usage_components:
            errors.append(f"{score_name}: component weight ve feature usage sözleşmesi farklı")
        if any(
            isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight <= 0
            for weight in score_weights.values()
        ):
            errors.append(f"{score_name}: component weight pozitif numeric olmalıdır")
        seen_features = set()
        for component_name, feature_name in components.items():
            if feature_name in seen_features:
                errors.append(
                    f"{score_name}.{component_name}: feature aynı score içinde iki kez kullanılmış"
                )
            seen_features.add(feature_name)
            definition = definitions.get(feature_name)
            if definition is None:
                errors.append(f"{score_name}.{component_name}: tanımsız feature {feature_name}")
                continue
            owners = {
                definition.get("owner"),
                *definition.get("secondaryOwners", []),
            }
            if score_name not in owners:
                errors.append(
                    f"{score_name}.{component_name}: {feature_name} için ownership izni yok"
                )
    return {"valid": not errors, "errors": errors}


def _numeric(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clamp_ratio(value):
    return max(0.0, min(1.0, float(value)))


def _linear_ratio(value, minimum, maximum):
    number = _numeric(value)
    if number is None:
        return None
    if maximum <= minimum:
        raise ValueError("maximum minimum'dan büyük olmalıdır")
    return _clamp_ratio((number - minimum) / (maximum - minimum))


def _mapped_ratio(value, mapping, default=None):
    if value is None:
        return default
    return mapping.get(value, default)


def _band_ratio(value, bands):
    number = _numeric(value)
    if number is None:
        return None
    for band in bands:
        if number >= float(band["minimum"]):
            return float(band["ratio"])
    return None


def _count_ratio(value, mapping, thresholds):
    number = _numeric(value)
    if number is None:
        return None
    if number <= 0:
        key = "zeroOrLess"
    elif number == thresholds["one"]:
        key = "one"
    elif number == thresholds["two"]:
        key = "two"
    elif number == thresholds["three"]:
        key = "three"
    else:
        key = "fourOrMore"
    return mapping.get(key)


def _boolean_ratio(value, mapping):
    if value is None:
        return None
    return mapping["true" if bool(value) else "false"]


def _score_detail(component_ratios, weights, *, penalize_missing=False, inputs=None):
    components = {}
    missing = []
    available_weight = 0.0
    earned_points = 0.0
    for component_name, weight in weights.items():
        ratio = component_ratios.get(component_name)
        if ratio is None:
            missing.append(component_name)
            if penalize_missing:
                available_weight += float(weight)
            continue
        ratio = _clamp_ratio(ratio)
        points = float(weight) * ratio
        components[component_name] = round(points, 4)
        earned_points += points
        available_weight += float(weight)
    raw_value = 0.0 if available_weight <= 0 else earned_points / available_weight * 100
    clamped_value = max(0.0, min(100.0, raw_value))
    return {
        "value": int(round(clamped_value)),
        "components": components,
        "availableComponentCount": len(components),
        "missingComponents": missing,
        "clamped": abs(raw_value - clamped_value) > 1e-9,
        "availableWeight": round(available_weight, 4),
        "componentInputs": copy.deepcopy(inputs or {}),
    }


def calculate_shadow_scores(features):
    """Pure V2-shadow score calculation; it never changes legacy decisions."""
    features = copy.deepcopy(features or {})
    transforms = SHADOW_SCORE_TRANSFORMS

    opportunity_transform = transforms["opportunity"]
    opportunity_inputs = {
        name: features.get(feature)
        for name, feature in SHADOW_SCORE_FEATURE_USAGE["opportunity"].items()
    }
    opportunity_ratios = {
        "normalizedMomentum": _linear_ratio(
            features.get("normalizedMove1h"), *opportunity_transform["normalizedMomentumRange"]
        ),
        "futuresRvol": _linear_ratio(
            features.get("relativeVolume15m"), *opportunity_transform["futuresRvolRange"]
        ),
        "breakoutRvol": (
            opportunity_transform["missingBreakoutRvolRatio"]
            if features.get("breakoutCandleRvol15m") is None
            else _linear_ratio(
                features.get("breakoutCandleRvol15m"),
                *opportunity_transform["breakoutRvolRange"],
            )
        ),
        "liquidity": _band_ratio(
            features.get("quoteVolume24h"), opportunity_transform["liquidityBands"]
        ),
        "openInterestMovement": (
            None if _numeric(features.get("openInterestChange1hPct")) is None
            else _clamp_ratio(
                abs(float(features["openInterestChange1hPct"]))
                / float(opportunity_transform["openInterestMovementScalePct"])
            )
        ),
        "takerParticipation": _linear_ratio(
            features.get("takerBuyShare1hPct"),
            *opportunity_transform["takerParticipationRange"],
        ),
        "cvdParticipation": _linear_ratio(
            features.get("cvdDeltaRatio1hPct"),
            *opportunity_transform["cvdParticipationRange"],
        ),
    }

    setup_transform = transforms["setupQuality"]
    setup_inputs = {
        name: features.get(feature)
        for name, feature in SHADOW_SCORE_FEATURE_USAGE["setupQuality"].items()
    }
    setup_boolean_ratios = setup_transform["booleanRatios"]
    setup_ratios = {
        "breakoutHolding": _boolean_ratio(features.get("breakoutHolding"), setup_boolean_ratios),
        "breakoutFreshness": _mapped_ratio(
            features.get("breakoutFreshness"), setup_transform["freshnessRatios"]
        ),
        "trendAlignment": _mapped_ratio(
            features.get("trend1h"), setup_transform["trendRatios"]
        ),
        "spotConfirmation": _mapped_ratio(
            features.get("spotConfirmation"), setup_transform["spotRatios"]
        ),
        "positioningCoherence": _mapped_ratio(
            features.get("positioningScenario"), setup_transform["positioningRatios"]
        ),
        "initialBreakoutHolding": _boolean_ratio(
            features.get("initialSetupHolding"), setup_boolean_ratios
        ),
        "latestAttemptHolding": _boolean_ratio(
            features.get("latestBreakoutAttemptHolding"), setup_boolean_ratios
        ),
        "attemptStructure": _count_ratio(
            features.get("breakoutAttemptCount"),
            setup_transform["attemptCountRatios"],
            setup_transform["attemptCountThresholds"],
        ),
        "retestQuality": _count_ratio(
            features.get("retestCount"),
            setup_transform["retestCountRatios"],
            setup_transform["retestCountThresholds"],
        ),
    }

    risk_transform = transforms["risk"]
    funding_rate = _numeric(features.get("fundingRatePct"))
    risk_inputs = {
        name: features.get(feature)
        for name, feature in SHADOW_SCORE_FEATURE_USAGE["risk"].items()
    }
    risk_ratios = {
        "emaDistance": _linear_ratio(
            features.get("emaDistanceAtr"), *risk_transform["emaDistanceRangeAtr"]
        ),
        "breakoutExtension": (
            risk_transform["missingBreakoutExtensionRatio"]
            if features.get("breakoutExtensionAtr") is None
            else _linear_ratio(
                features.get("breakoutExtensionAtr"),
                *risk_transform["breakoutExtensionRangeAtr"],
            )
        ),
        "fundingCrowding": (
            None if funding_rate is None else
            0.0 if funding_rate <= float(risk_transform["fundingCrowdingPositiveFloorPct"]) else _linear_ratio(
                funding_rate, *risk_transform["fundingCrowdingRangePct"]
            )
        ),
        "positioningRisk": _mapped_ratio(
            features.get("positioningScenario"), risk_transform["positioningRatios"]
        ),
        "liquidityRisk": _band_ratio(
            features.get("quoteVolume24h"), risk_transform["liquidityBands"]
        ),
        "spotLeverageRisk": _mapped_ratio(
            features.get("spotConfirmation"), risk_transform["spotRatios"]
        ),
        "excessVolatilityRisk": _boolean_ratio(
            features.get("excessVolatilityRisk"), risk_transform["derivedRiskRatios"]
        ),
        "buyerAbsorptionRisk": _boolean_ratio(
            features.get("buyerAbsorptionRisk"), risk_transform["derivedRiskRatios"]
        ),
        "leverageOnlyMove": _boolean_ratio(
            features.get("leverageOnlyMove"), risk_transform["derivedRiskRatios"]
        ),
    }

    confidence_transform = transforms["confidence"]
    confidence_inputs = {
        name: features.get(feature)
        for name, feature in SHADOW_SCORE_FEATURE_USAGE["confidence"].items()
    }
    oi_window = _numeric(features.get("openInterestWindowMinutes"))
    oi_minimum = float(confidence_transform["oiWindowMinimumMinutes"])
    oi_maximum = float(confidence_transform["oiWindowMaximumMinutes"])
    oi_decay = float(confidence_transform["oiAlignmentDecayMinutes"])
    boolean_ratios = confidence_transform["booleanRatios"]
    confidence_ratios = {
        "dataQuality": _mapped_ratio(
            features.get("dataQuality"), confidence_transform["dataQualityRatios"]
        ),
        "oiAvailability": _boolean_ratio(features.get("oiDataAvailable"), boolean_ratios),
        "fundingAvailability": _boolean_ratio(features.get("fundingDataAvailable"), boolean_ratios),
        "spotAvailability": (
            1.0 if features.get("spotDataQuality") == "NOT_APPLICABLE"
            else _boolean_ratio(features.get("spotDataAvailable"), boolean_ratios)
        ),
        "spotDataQuality": _mapped_ratio(
            features.get("spotDataQuality"), confidence_transform["spotDataQualityRatios"]
        ),
        "timeAlignment": _boolean_ratio(features.get("timeAlignmentAvailable"), boolean_ratios),
        "oiWindowAlignment": (
            None if oi_window is None else
            1.0 if oi_minimum <= oi_window <= oi_maximum
            else max(0.0, 1.0 - min(
                abs(oi_window - oi_minimum), abs(oi_window - oi_maximum),
            ) / oi_decay)
        ),
    }

    details = {
        "opportunity": _score_detail(
            opportunity_ratios, SHADOW_SCORE_COMPONENT_WEIGHTS["opportunity"],
            inputs=opportunity_inputs,
        ),
        "setupQuality": _score_detail(
            setup_ratios, SHADOW_SCORE_COMPONENT_WEIGHTS["setupQuality"],
            inputs=setup_inputs,
        ),
        "risk": _score_detail(
            risk_ratios, SHADOW_SCORE_COMPONENT_WEIGHTS["risk"],
            inputs=risk_inputs,
        ),
        "confidence": _score_detail(
            confidence_ratios, SHADOW_SCORE_COMPONENT_WEIGHTS["confidence"],
            penalize_missing=True, inputs=confidence_inputs,
        ),
    }
    scores = {name: details[name]["value"] for name in SHADOW_SCORE_NAMES}
    return {"scores": scores, "scoreDetails": details}


def extract_shadow_score_features(item):
    return {
        feature: copy.deepcopy(item.get(feature))
        for feature in MODEL_INPUT_FEATURES
    }


def normalize_shadow_scores(scores):
    if not isinstance(scores, dict):
        return {}
    normalized = {}
    for name in SHADOW_SCORE_NAMES:
        value = _numeric(scores.get(name))
        if value is not None:
            normalized[name] = int(round(max(0.0, min(100.0, value))))
    return normalized


def extract_opportunity_features(result):
    """Return only raw/derived market features used by the shadow classifier."""
    fields = {
        "normalizedMove1h", "relativeVolume15m",
        "spotRvol15m", "spotConfirmation", "fundingRatePct",
        "openInterestChange1hPct", "takerBuyShare1hPct", "breakoutHolding",
        "breakoutFreshness", "barsSinceBreakout", "initialSetupHolding",
        "latestBreakoutAttemptHolding", "latestBreakoutAttempt",
        "breakoutAttemptCount", "retestCount", "trend1h", "emaDistanceAtr",
        "breakoutExtensionAtr", "excessVolatilityRisk", "buyerAbsorptionRisk",
        "leverageOnlyMove", "dataQuality",
    }
    return {field: copy.deepcopy(result.get(field)) for field in fields}


def _opportunity_numeric(features, name):
    return _numeric(features.get(name))


def _opportunity_bool(features, name):
    value = features.get(name)
    return None if value is None else bool(value)


def classify_opportunity(features):
    """Pure shadow classifier based only on raw/derived market features."""
    features = copy.deepcopy(features or {})
    rules = OPPORTUNITY_CLASSIFICATION_RULES
    funding = _opportunity_numeric(features, "fundingRatePct")
    oi_change = _opportunity_numeric(features, "openInterestChange1hPct")
    taker_share = _opportunity_numeric(features, "takerBuyShare1hPct")
    normalized_move = _opportunity_numeric(features, "normalizedMove1h")
    futures_rvol = _opportunity_numeric(features, "relativeVolume15m")
    spot_rvol = _opportunity_numeric(features, "spotRvol15m")
    ema_distance = _opportunity_numeric(features, "emaDistanceAtr")
    breakout_extension = _opportunity_numeric(features, "breakoutExtensionAtr")
    retest_count = int(features.get("retestCount") or 0)
    attempt_count = int(features.get("breakoutAttemptCount") or 0)
    bars_since = features.get("barsSinceBreakout")
    breakout_holding = _opportunity_bool(features, "breakoutHolding") is True
    initial_holding = _opportunity_bool(features, "initialSetupHolding") is True
    latest_holding_value = _opportunity_bool(features, "latestBreakoutAttemptHolding")
    latest_attempt = features.get("latestBreakoutAttempt") or {}
    latest_failed = (
        latest_attempt.get("status") == BREAKOUT_ATTEMPT_FAILED
        or (attempt_count > 0 and latest_holding_value is False)
    )
    spot_status = features.get("spotConfirmation")
    freshness = features.get("breakoutFreshness")
    trend = features.get("trend1h")
    excess_risk = bool(features.get("excessVolatilityRisk"))
    absorption_risk = bool(features.get("buyerAbsorptionRisk"))
    leverage_only = bool(features.get("leverageOnlyMove"))

    squeeze_rule = rules["squeeze"]
    squeeze = (
        funding is not None
        and funding < squeeze_rule["maximumFundingRatePct"]
        and oi_change is not None
        and oi_change >= squeeze_rule["minimumOpenInterestChangePct"]
        and taker_share is not None
        and taker_share >= squeeze_rule["minimumTakerBuyShare1hPct"]
        and breakout_holding is squeeze_rule["requiresBreakoutHolding"]
    )
    spot_rule = rules["spotLed"]
    spot_led = (
        breakout_holding is spot_rule["requiresBreakoutHolding"]
        and spot_status in spot_rule["statuses"]
        and spot_rvol is not None
        and futures_rvol is not None
        and spot_rvol >= spot_rule["minimumSpotRvol"]
        and spot_rvol >= futures_rvol * spot_rule["minimumSpotToFuturesRvolRatio"]
    )
    retest_rule = rules["breakoutRetest"]
    breakout_retest = (
        retest_count >= retest_rule["minimumRetestCount"]
        and initial_holding is retest_rule["requiresInitialHolding"]
        and latest_holding_value is retest_rule["requiresLatestAttemptHolding"]
    )
    quality_rule = rules["qualityBreakout"]
    quality_breakout = (
        breakout_holding is quality_rule["requiresBreakoutHolding"]
        and freshness in quality_rule["freshness"]
        and trend in quality_rule["trend"]
        and (not quality_rule["requiresLatestAttemptNotFailed"] or not latest_failed)
        and not any(bool(features.get(name)) for name in quality_rule["forbiddenRiskFeatures"])
    )
    pre_rule = rules["preBreakoutMomentum"]
    pre_breakout = (
        breakout_holding is pre_rule["requiresBreakoutHolding"]
        and freshness not in pre_rule["forbiddenFreshness"]
        and (not pre_rule["requiresNoFailedLatestAttempt"] or not latest_failed)
        and normalized_move is not None
        and normalized_move >= pre_rule["minimumNormalizedMove"]
        and futures_rvol is not None
        and futures_rvol >= pre_rule["minimumFuturesRvol"]
    )
    speculative_rule = rules["speculativeAcceleration"]
    speculative = (
        any(bool(features.get(name)) for name in speculative_rule["riskFeaturesAny"])
        or (
            normalized_move is not None
            and normalized_move >= speculative_rule["minimumNormalizedMoveFallback"]
            and futures_rvol is not None
            and futures_rvol >= speculative_rule["minimumFuturesRvolFallback"]
            and spot_status in speculative_rule["weakSpotStatuses"]
        )
    )
    candidates = {
        "SQUEEZE_SETUP": squeeze,
        "SPOT_LED_BREAKOUT": spot_led,
        "BREAKOUT_RETEST": breakout_retest,
        "QUALITY_BREAKOUT": quality_breakout,
        "PRE_BREAKOUT_MOMENTUM": pre_breakout,
        "SPECULATIVE_ACCELERATION": speculative,
        "UNCLASSIFIED": True,
    }
    opportunity_type = next(
        name for name in OPPORTUNITY_TYPE_PRIORITY if candidates.get(name, False)
    )

    tags = []
    tag_rules = rules["tags"]
    if (
        spot_status in {"STRONG", "MODERATE"}
        and spot_rvol is not None and futures_rvol is not None
        and spot_rvol >= futures_rvol * tag_rules["spotLedMinimumRatio"]
    ):
        tags.append("SPOT_LED")
    if (
        futures_rvol is not None
        and futures_rvol >= tag_rules["futuresLedMinimumRvol"]
        and (
            spot_rvol is None
            or spot_rvol <= futures_rvol * tag_rules["futuresLedMaximumSpotToFuturesRatio"]
        )
    ):
        tags.append("FUTURES_LED")
    if funding is not None and funding < 0:
        tags.append("NEGATIVE_FUNDING")
    if oi_change is not None and oi_change > tag_rules["oiExpansionThresholdPct"]:
        tags.append("OI_EXPANDING")
    if oi_change is not None and oi_change < tag_rules["oiContractionThresholdPct"]:
        tags.append("OI_CONTRACTING")
    if funding is not None and funding >= tag_rules["longCrowdingFundingPct"]:
        tags.append("LONG_CROWDED")
    if (
        freshness in tag_rules["earlyStageFreshness"]
        or (isinstance(bars_since, int) and bars_since <= tag_rules["earlyStageMaximumBars"])
    ):
        tags.append("EARLY_STAGE")
    overextended = (
        excess_risk
        or (ema_distance is not None and ema_distance > tag_rules["overextendedEmaDistanceAtr"])
        or (
            breakout_extension is not None
            and breakout_extension > tag_rules["overextendedBreakoutExtensionAtr"]
        )
    )
    if overextended:
        tags.append("OVEREXTENDED")
    if absorption_risk:
        tags.append("ABSORPTION_RISK")
    if latest_failed:
        tags.append("FAILED_LATEST_ATTEMPT")
    if initial_holding:
        tags.append("INITIAL_BREAKOUT_HOLDING")
    if overextended and (absorption_risk or leverage_only or (oi_change is not None and oi_change < 0)):
        tags.append("EXHAUSTION_RISK")
    if freshness == "FAILED_BREAKOUT" or latest_failed:
        tags.append("FAILED_SETUP")

    reason_by_type = {
        "SQUEEZE_SETUP": "NEGATIVE_FUNDING_OI_AND_TAKER_SQUEEZE",
        "SPOT_LED_BREAKOUT": "SPOT_PARTICIPATION_LEADS_BREAKOUT",
        "BREAKOUT_RETEST": "INITIAL_BREAKOUT_HELD_SUCCESSFUL_RETEST",
        "QUALITY_BREAKOUT": "FRESH_ALIGNED_BREAKOUT_STRUCTURE",
        "PRE_BREAKOUT_MOMENTUM": "MOMENTUM_BUILDING_BELOW_RESISTANCE",
        "SPECULATIVE_ACCELERATION": "ACCELERATION_WITH_SPECULATIVE_RISK",
        "UNCLASSIFIED": "NO_PRIMARY_OPPORTUNITY_RULE_MATCHED",
    }
    reason_codes = [reason_by_type[opportunity_type]]
    reason_codes.extend(f"TAG_{tag}" for tag in tags)
    quality = "PARTIAL" if features.get("dataQuality") == "PARTIAL" else "COMPLETE"
    return {
        "opportunityType": opportunity_type,
        "opportunityTags": tags,
        "opportunityReasonCodes": reason_codes,
        "classificationQuality": quality,
        "opportunityClassificationVersion": OPPORTUNITY_CLASSIFICATION_VERSION,
    }


def empty_opportunity_lifecycle():
    return {
        "opportunityClassificationVersion": OPPORTUNITY_CLASSIFICATION_VERSION,
        "initialOpportunityType": None,
        "latestOpportunityType": None,
        "latestOpportunityTags": [],
        "latestOpportunityReasonCodes": [],
        "opportunityTypeHistory": [],
    }


def _normalized_opportunity_snapshot(item):
    opportunity_type = item.get("opportunityType")
    if opportunity_type not in OPPORTUNITY_PRIMARY_TYPES:
        return None
    return {
        "type": opportunity_type,
        "tags": list(dict.fromkeys(item.get("opportunityTags") or [])),
        "reasonCodes": list(dict.fromkeys(item.get("opportunityReasonCodes") or [])),
        "quality": item.get("classificationQuality", "COMPLETE"),
        "version": item.get(
            "opportunityClassificationVersion", OPPORTUNITY_CLASSIFICATION_VERSION
        ),
    }


def new_opportunity_lifecycle(item, entered_at):
    tracking = empty_opportunity_lifecycle()
    snapshot = _normalized_opportunity_snapshot(item)
    if not snapshot or snapshot["quality"] == "PARTIAL":
        return tracking
    tracking.update({
        "opportunityClassificationVersion": snapshot["version"],
        "initialOpportunityType": snapshot["type"],
        "latestOpportunityType": snapshot["type"],
        "latestOpportunityTags": copy.deepcopy(snapshot["tags"]),
        "latestOpportunityReasonCodes": copy.deepcopy(snapshot["reasonCodes"]),
        "opportunityTypeHistory": [{
            "type": snapshot["type"],
            "enteredAt": entered_at,
            "reasonCodes": copy.deepcopy(snapshot["reasonCodes"]),
        }],
    })
    return tracking


def migrate_opportunity_lifecycle(record):
    defaults = empty_opportunity_lifecycle()
    snapshot = record.get("initialSnapshot") or {}
    snapshot_type = snapshot.get("opportunityType")
    if (
        snapshot.get("classificationQuality") == "PARTIAL"
        or snapshot_type not in OPPORTUNITY_PRIMARY_TYPES
    ):
        snapshot_type = None
    for key, value in defaults.items():
        record.setdefault(key, copy.deepcopy(value))
    if record.get("initialOpportunityType") not in OPPORTUNITY_PRIMARY_TYPES:
        record["initialOpportunityType"] = snapshot_type
    if record.get("latestOpportunityType") not in OPPORTUNITY_PRIMARY_TYPES:
        record["latestOpportunityType"] = record.get("initialOpportunityType")
    history = []
    seen = set()
    for entry in record.get("opportunityTypeHistory") or []:
        if not isinstance(entry, dict) or entry.get("type") not in OPPORTUNITY_PRIMARY_TYPES:
            continue
        key = (entry.get("type"), entry.get("enteredAt"))
        if key in seen:
            continue
        seen.add(key)
        history.append({
            "type": entry["type"],
            "enteredAt": entry.get("enteredAt"),
            "reasonCodes": list(dict.fromkeys(entry.get("reasonCodes") or [])),
        })
    if not history and record.get("initialOpportunityType"):
        history.append({
            "type": record["initialOpportunityType"],
            "enteredAt": record.get("firstSeenAt"),
            "reasonCodes": copy.deepcopy(snapshot.get("opportunityReasonCodes") or []),
        })
    record["opportunityTypeHistory"] = history
    return record


def merge_opportunity_lifecycle(record, item, entered_at):
    migrate_opportunity_lifecycle(record)
    snapshot = _normalized_opportunity_snapshot(item)
    if not snapshot or snapshot["quality"] == "PARTIAL":
        return False
    previous_type = record.get("latestOpportunityType")
    if record.get("initialOpportunityType") is None:
        record["initialOpportunityType"] = snapshot["type"]
    record.update({
        "opportunityClassificationVersion": snapshot["version"],
        "latestOpportunityType": snapshot["type"],
        "latestOpportunityTags": copy.deepcopy(snapshot["tags"]),
        "latestOpportunityReasonCodes": copy.deepcopy(snapshot["reasonCodes"]),
    })
    changed = previous_type is not None and previous_type != snapshot["type"]
    history = record["opportunityTypeHistory"]
    if not history or history[-1].get("type") != snapshot["type"]:
        history.append({
            "type": snapshot["type"],
            "enteredAt": entered_at,
            "reasonCodes": copy.deepcopy(snapshot["reasonCodes"]),
        })
    return changed


def opportunity_lifecycle_view(record):
    migrate_opportunity_lifecycle(record)
    return {
        "opportunityClassificationVersion": record.get("opportunityClassificationVersion"),
        "initialOpportunityType": record.get("initialOpportunityType"),
        "latestOpportunityType": record.get("latestOpportunityType"),
        "latestOpportunityTags": copy.deepcopy(record.get("latestOpportunityTags", [])),
        "latestOpportunityReasonCodes": copy.deepcopy(
            record.get("latestOpportunityReasonCodes", [])
        ),
        "opportunityTypeHistory": copy.deepcopy(record.get("opportunityTypeHistory", [])),
    }


def preserve_opportunity_classification_for_partial(item, record):
    migrate_opportunity_lifecycle(record)
    if item.get("dataQuality") != "PARTIAL":
        return
    raw = item.setdefault("rawEvaluation", {})
    for key in (
        "opportunityType", "opportunityTags", "opportunityReasonCodes",
        "classificationQuality", "opportunityClassificationVersion",
    ):
        raw[key] = copy.deepcopy(item.get(key))
    if record.get("latestOpportunityType") is not None:
        item.update({
            "opportunityType": record.get("latestOpportunityType"),
            "opportunityTags": copy.deepcopy(record.get("latestOpportunityTags", [])),
            "opportunityReasonCodes": copy.deepcopy(
                record.get("latestOpportunityReasonCodes", [])
            ),
            "opportunityClassificationVersion": record.get(
                "opportunityClassificationVersion", OPPORTUNITY_CLASSIFICATION_VERSION
            ),
        })
    item["classificationQuality"] = "PARTIAL"
    item["opportunityTypeChanged"] = False



def extract_market_phase_features(result):
    """Return only raw/derived features used by the market phase state machine."""
    fields = {
        "normalizedMove1h", "relativeVolume15m", "takerBuyShare1hPct",
        "cvdDeltaRatio1hPct", "openInterestChange1hPct", "breakoutHolding",
        "breakoutFreshness", "initialSetupHolding", "latestBreakoutAttemptHolding",
        "latestBreakoutAttempt", "breakoutAttemptCount", "retestCount",
        "emaDistanceAtr", "breakoutExtensionAtr", "buyerAbsorptionRisk",
        "excessVolatilityRisk", "leverageOnlyMove", "fundingRatePct", "dataQuality",
    }
    return {field: copy.deepcopy(result.get(field)) for field in fields}


def _phase_numeric(snapshot, name):
    return _numeric((snapshot or {}).get(name))


def _phase_bool(snapshot, name):
    value = (snapshot or {}).get(name)
    return None if value is None else bool(value)


def _ratio_increase(current, previous, minimum_ratio):
    if current is None or previous is None:
        return False
    denominator = max(abs(previous), 1e-9)
    return current >= previous + denominator * minimum_ratio


def _ratio_drop(current, previous, minimum_ratio):
    if current is None or previous is None:
        return False
    denominator = max(abs(previous), 1e-9)
    return current <= previous - denominator * minimum_ratio


def infer_market_phase_candidate(current_snapshot, previous_snapshot=None, lifecycle=None):
    """Pure raw-feature phase inference; legacy/shadow scores are deliberately ignored."""
    current = copy.deepcopy(current_snapshot or {})
    previous = copy.deepcopy(previous_snapshot or {})
    lifecycle = copy.deepcopy(lifecycle or {})
    current_phase = lifecycle.get("latestMarketPhase")
    if current_phase not in MARKET_PHASES:
        current_phase = "IGNITION"
    if current_phase == "FAILED":
        return {"candidate": "FAILED", "reasonCodes": ["PHASE_ALREADY_FAILED"]}

    rules = MARKET_PHASE_INFERENCE_RULES
    freshness = current.get("breakoutFreshness")
    attempt_count = int(current.get("breakoutAttemptCount") or 0)
    initial_holding = _phase_bool(current, "initialSetupHolding")
    latest_holding = _phase_bool(current, "latestBreakoutAttemptHolding")
    latest_attempt = current.get("latestBreakoutAttempt") or {}
    structural_failure = (
        freshness in rules["failed"]["freshness"]
        or (
            rules["failed"]["requiresKnownAttemptForInitialFailure"]
            and attempt_count > 0 and initial_holding is False
        )
        or (
            latest_attempt.get("status") == BREAKOUT_ATTEMPT_FAILED
            and initial_holding is False
        )
    )
    if structural_failure:
        return {"candidate": "FAILED", "reasonCodes": ["STRUCTURAL_BREAKOUT_FAILURE"]}

    normalized = _phase_numeric(current, "normalizedMove1h")
    previous_normalized = _phase_numeric(previous, "normalizedMove1h")
    rvol = _phase_numeric(current, "relativeVolume15m")
    previous_rvol = _phase_numeric(previous, "relativeVolume15m")
    taker = _phase_numeric(current, "takerBuyShare1hPct")
    previous_taker = _phase_numeric(previous, "takerBuyShare1hPct")
    cvd = _phase_numeric(current, "cvdDeltaRatio1hPct")
    previous_cvd = _phase_numeric(previous, "cvdDeltaRatio1hPct")
    oi = _phase_numeric(current, "openInterestChange1hPct")
    previous_oi = _phase_numeric(previous, "openInterestChange1hPct")
    retests = int(current.get("retestCount") or 0)
    holding = (
        _phase_bool(current, "breakoutHolding") is True
        or initial_holding is True
    ) and latest_holding is not False

    expansion = rules["expansion"]
    strengthening = []
    reacceleration_reasons = []
    reason_policy = MARKET_PHASE_REASON_CODE_POLICY["reExpansion"]
    if _ratio_increase(normalized, previous_normalized, expansion["normalizedMoveIncreaseRatio"]):
        strengthening.append("NORMALIZED_MOVE_ACCELERATING")
        reacceleration_reasons.append(reason_policy["normalizedMove"])
    if _ratio_increase(rvol, previous_rvol, expansion["futuresRvolIncreaseRatio"]):
        strengthening.append("RVOL_ACCELERATING")
        reacceleration_reasons.append(reason_policy["relativeVolume"])
    if taker is not None and previous_taker is not None and taker >= previous_taker + expansion["takerBuyIncreasePoints"]:
        strengthening.append("TAKER_PARTICIPATION_INCREASING")
        reacceleration_reasons.append(reason_policy["takerParticipation"])
    if cvd is not None and previous_cvd is not None and cvd >= previous_cvd + expansion["cvdIncreasePoints"]:
        strengthening.append("CVD_PARTICIPATION_INCREASING")
        reacceleration_reasons.append(reason_policy["cvdParticipation"])
    if oi is not None and previous_oi is not None and oi >= previous_oi + expansion["openInterestIncreasePoints"]:
        strengthening.append("OPEN_INTEREST_EXPANDING")
        reacceleration_reasons.append(reason_policy["openInterest"])
    absolute_expansion = []
    if normalized is not None and normalized >= expansion["minimumNormalizedMove"]:
        absolute_expansion.append("NORMALIZED_MOVE_ACTIVE")
    if rvol is not None and rvol >= expansion["minimumFuturesRvol"]:
        absolute_expansion.append("RVOL_ACTIVE")
    if taker is not None and taker >= expansion["minimumTakerBuySharePct"]:
        absolute_expansion.append("TAKER_BUYING_ACTIVE")
    if cvd is not None and cvd >= expansion["minimumCvdDeltaRatioPct"]:
        absolute_expansion.append("CVD_NON_NEGATIVE")

    decay = rules["decay"]
    weakening = []
    if _ratio_drop(normalized, previous_normalized, decay["normalizedMoveDropRatio"]):
        weakening.append("NORMALIZED_MOVE_WEAKENING")
    if _ratio_drop(rvol, previous_rvol, decay["futuresRvolDropRatio"]):
        weakening.append("RVOL_WEAKENING")
    if taker is not None and previous_taker is not None and taker <= previous_taker - decay["takerBuyDropPoints"]:
        weakening.append("TAKER_PARTICIPATION_WEAKENING")
    if cvd is not None and previous_cvd is not None and cvd <= previous_cvd - decay["cvdDropPoints"]:
        weakening.append("CVD_PARTICIPATION_WEAKENING")
    if oi is not None and previous_oi is not None and oi <= previous_oi - decay["openInterestDropPoints"]:
        weakening.append("OPEN_INTEREST_WEAKENING")
    if taker is not None and taker < decay["weakTakerBuySharePct"]:
        weakening.append("TAKER_PARTICIPATION_WEAK")
    if cvd is not None and cvd < decay["weakCvdDeltaRatioPct"]:
        weakening.append("CVD_NEGATIVE")
    if oi is not None and oi < decay["weakOpenInterestChangePct"]:
        weakening.append("OPEN_INTEREST_CONTRACTING")
    weakening = list(dict.fromkeys(weakening))

    derived_risks = [
        name for name in ("buyerAbsorptionRisk", "excessVolatilityRisk", "leverageOnlyMove")
        if bool(current.get(name))
    ]
    exhaustion = rules["exhaustion"]
    ema_distance = _phase_numeric(current, "emaDistanceAtr")
    breakout_extension = _phase_numeric(current, "breakoutExtensionAtr")
    funding = _phase_numeric(current, "fundingRatePct")
    if ema_distance is not None and ema_distance >= exhaustion["emaDistanceRiskAtr"]:
        derived_risks.append("emaDistanceRisk")
    if (
        breakout_extension is not None
        and breakout_extension >= exhaustion["breakoutExtensionRiskAtr"]
    ):
        derived_risks.append("breakoutExtensionRisk")
    if funding is not None and funding >= exhaustion["fundingCrowdingPct"]:
        derived_risks.append("fundingCrowdingRisk")
    derived_risks = list(dict.fromkeys(derived_risks))
    exhaustion_supported = (
        len(derived_risks) >= exhaustion["immediateDerivedRiskCount"]
        or (
            len(derived_risks) >= exhaustion["minimumDerivedRiskCount"]
            and len(weakening) >= exhaustion["minimumWeakeningEvidenceCount"]
        )
    )

    # EXHAUSTION is evaluated independently from the normal expansion/decay ordering.
    # A cooling risk profile must be observable as the contracted EXHAUSTION -> DECAY edge.
    if current_phase == "EXHAUSTION":
        if exhaustion_supported:
            return {
                "candidate": "EXHAUSTION",
                "reasonCodes": [
                    "CURRENT_PHASE_STABLE",
                    *(f"RISK_{name}" for name in derived_risks),
                    *weakening,
                ],
            }
        return {
            "candidate": rules["exhaustionRecovery"]["candidateWhenPressureCools"],
            "reasonCodes": list(MARKET_PHASE_REASON_CODE_POLICY["exhaustionRecovery"]),
        }

    if not previous:
        return {"candidate": "IGNITION", "reasonCodes": ["FIRST_COMPLETE_OBSERVATION"]}

    if current_phase in {"EXPANSION", "DECAY"} and exhaustion_supported:
        return {
            "candidate": "EXHAUSTION",
            "reasonCodes": [*(f"RISK_{name}" for name in derived_risks), *weakening],
        }

    latest_failed = latest_attempt.get("status") == BREAKOUT_ATTEMPT_FAILED or latest_holding is False
    if current_phase in {"EXPANSION", "ACCEPTANCE", "DECAY"} and (
        len(weakening) >= decay["minimumWeakeningEvidenceCount"]
        or (latest_failed and initial_holding is True)
    ):
        reasons = list(weakening)
        if latest_failed and initial_holding is True:
            reasons.append("LATEST_BREAKOUT_ATTEMPT_FAILED")
        return {"candidate": "DECAY", "reasonCodes": reasons}

    # ACCEPTANCE may re-enter EXPANSION only after measurable acceleration versus
    # the previous COMPLETE snapshot; high absolute values alone are insufficient.
    re_expansion = rules["reExpansion"]
    re_expansion_supported = (
        current_phase == "ACCEPTANCE"
        and (not re_expansion["requiresHolding"] or holding)
        and (not re_expansion["requiresNoDerivedRisk"] or not derived_risks)
        and len(strengthening) >= re_expansion["minimumStrengtheningEvidenceCount"]
        and len(absolute_expansion) >= re_expansion["minimumAbsoluteEvidenceCount"]
    )
    if re_expansion_supported:
        return {
            "candidate": "EXPANSION",
            "reasonCodes": list(dict.fromkeys([
                reason_policy["summary"], *reacceleration_reasons,
            ])),
        }

    acceptance = rules["acceptance"]
    acceptance_supported = (
        current_phase in {"EXPANSION", "ACCEPTANCE"}
        and holding
        and retests >= acceptance["minimumRetestCount"]
        and normalized is not None and normalized >= acceptance["minimumNormalizedMove"]
        and rvol is not None and rvol >= acceptance["minimumFuturesRvol"]
        and not derived_risks
        and (not acceptance["requiresInitialHolding"] or initial_holding is True)
        and (not acceptance["requiresLatestAttemptNotFailed"] or not latest_failed)
    )
    if acceptance_supported:
        return {"candidate": "ACCEPTANCE", "reasonCodes": ["BREAKOUT_ACCEPTED_AFTER_RETEST"]}

    # ACCEPTANCE is deliberately excluded here; its only route back to expansion is
    # the versioned reExpansion rule above.
    expansion_supported = (
        current_phase in {"IGNITION", "EXPANSION", "DECAY"}
        and holding and not derived_risks
        and (
            len(absolute_expansion) >= expansion["minimumAbsoluteEvidenceCount"]
            or len(strengthening) >= expansion["minimumStrengtheningEvidenceCount"]
        )
    )
    if expansion_supported:
        return {
            "candidate": "EXPANSION",
            "reasonCodes": list(dict.fromkeys([*absolute_expansion, *strengthening])),
        }
    return {"candidate": current_phase, "reasonCodes": ["CURRENT_PHASE_STABLE"]}


def empty_market_phase_lifecycle():
    return {
        "marketPhaseVersion": MARKET_PHASE_VERSION,
        "initialMarketPhase": None,
        "latestMarketPhase": None,
        "latestMarketPhaseReasonCodes": [],
        "phaseHistory": [],
        "pendingPhaseCandidate": None,
        "pendingPhaseCount": 0,
        "latestPhaseFeatureSnapshot": None,
    }


def migrate_market_phase_lifecycle(record):
    defaults = empty_market_phase_lifecycle()
    for key, value in defaults.items():
        record.setdefault(key, copy.deepcopy(value))
    snapshot = record.get("initialSnapshot") or {}
    initial = record.get("initialMarketPhase")
    if initial not in MARKET_PHASES:
        snapshot_phase = snapshot.get("marketPhase")
        initial = snapshot_phase if snapshot_phase in MARKET_PHASES else "IGNITION"
        record["initialMarketPhase"] = initial
    if record.get("latestMarketPhase") not in MARKET_PHASES:
        record["latestMarketPhase"] = initial
    history = []
    seen = set()
    for entry in record.get("phaseHistory") or []:
        if not isinstance(entry, dict) or entry.get("phase") not in MARKET_PHASES:
            continue
        key = (entry.get("phase"), entry.get("enteredAt"))
        if key in seen:
            continue
        seen.add(key)
        history.append({
            "phase": entry["phase"],
            "enteredAt": entry.get("enteredAt"),
            "reasonCodes": list(dict.fromkeys(entry.get("reasonCodes") or [])),
        })
    if not history:
        history.append({
            "phase": initial,
            "enteredAt": record.get("firstSeenAt"),
            "reasonCodes": ["INITIAL_IGNITION"],
        })
    record["phaseHistory"] = history
    if record.get("pendingPhaseCandidate") not in MARKET_PHASES:
        record["pendingPhaseCandidate"] = None
        record["pendingPhaseCount"] = 0
    if not isinstance(record.get("latestPhaseFeatureSnapshot"), dict):
        record["latestPhaseFeatureSnapshot"] = None
    record["marketPhaseVersion"] = record.get("marketPhaseVersion") or MARKET_PHASE_VERSION
    return record


def _phase_confirmation_steps(source_phase, candidate):
    return int(PHASE_CONFIRMATION_STEPS.get(f"{source_phase}->{candidate}", 1))


def apply_market_phase_candidate(record, candidate, reason_codes, entered_at):
    """Apply a candidate to lifecycle state with transition validation and hysteresis."""
    migrate_market_phase_lifecycle(record)
    source = record["latestMarketPhase"]
    reasons = list(dict.fromkeys(reason_codes or []))
    if candidate not in MARKET_PHASES:
        record["pendingPhaseCandidate"] = None
        record["pendingPhaseCount"] = 0
        return {
            "candidate": candidate,
            "phase": source,
            "reasonCodes": [*reasons, "UNKNOWN_MARKET_PHASE_CANDIDATE"],
            "confirmationCount": 0,
            "changed": False,
        }
    if candidate == source:
        record["pendingPhaseCandidate"] = None
        record["pendingPhaseCount"] = 0
        record["latestMarketPhaseReasonCodes"] = copy.deepcopy(reasons)
        return {
            "candidate": candidate, "phase": source,
            "reasonCodes": reasons, "confirmationCount": 0, "changed": False,
        }
    if candidate not in MARKET_PHASE_TRANSITIONS.get(source, ()):
        record["pendingPhaseCandidate"] = None
        record["pendingPhaseCount"] = 0
        invalid = f"INVALID_TRANSITION_{source}_TO_{candidate}"
        record["latestMarketPhaseReasonCodes"] = [*reasons, invalid]
        return {
            "candidate": candidate, "phase": source,
            "reasonCodes": [*reasons, invalid], "confirmationCount": 0,
            "changed": False,
        }
    required = _phase_confirmation_steps(source, candidate)
    if required <= 1:
        count = required
    elif record.get("pendingPhaseCandidate") == candidate:
        count = int(record.get("pendingPhaseCount") or 0) + 1
    else:
        count = 1
    if count < required:
        record["pendingPhaseCandidate"] = candidate
        record["pendingPhaseCount"] = count
        record["latestMarketPhaseReasonCodes"] = copy.deepcopy(reasons)
        return {
            "candidate": candidate, "phase": source,
            "reasonCodes": reasons, "confirmationCount": count, "changed": False,
        }
    record["latestMarketPhase"] = candidate
    record["latestMarketPhaseReasonCodes"] = copy.deepcopy(reasons)
    record["pendingPhaseCandidate"] = None
    record["pendingPhaseCount"] = 0
    if not record["phaseHistory"] or record["phaseHistory"][-1].get("phase") != candidate:
        record["phaseHistory"].append({
            "phase": candidate,
            "enteredAt": entered_at,
            "reasonCodes": copy.deepcopy(reasons),
        })
    return {
        "candidate": candidate, "phase": candidate,
        "reasonCodes": reasons, "confirmationCount": 0, "changed": True,
    }


def initialize_market_phase_snapshot(item):
    """Ensure additive raw phase fields exist before initial snapshot capture."""
    if item.get("marketPhaseVersion") == MARKET_PHASE_VERSION:
        return item
    inference = infer_market_phase_candidate(
        extract_market_phase_features(item), None, {"latestMarketPhase": "IGNITION"}
    )
    item.update({
        "marketPhaseCandidate": inference["candidate"],
        "marketPhase": "IGNITION",
        "marketPhaseReasonCodes": copy.deepcopy(inference["reasonCodes"]),
        "phaseConfirmationCount": 0,
        "marketPhaseVersion": MARKET_PHASE_VERSION,
        "marketPhaseChanged": False,
    })
    return item


def new_market_phase_lifecycle(item, entered_at):
    tracking = empty_market_phase_lifecycle()
    tracking.update({
        "initialMarketPhase": "IGNITION",
        "latestMarketPhase": "IGNITION",
        "latestMarketPhaseReasonCodes": ["INITIAL_IGNITION"],
        "phaseHistory": [{
            "phase": "IGNITION", "enteredAt": entered_at,
            "reasonCodes": ["INITIAL_IGNITION"],
        }],
    })
    return tracking


def merge_market_phase_lifecycle(record, item, entered_at):
    migrate_market_phase_lifecycle(record)
    current_features = extract_market_phase_features(item)
    breakout_view = breakout_lifecycle_view(record)
    for key in (
        "initialSetupHolding", "latestBreakoutAttemptHolding",
        "latestBreakoutAttempt", "breakoutAttemptCount", "retestCount",
    ):
        if key in breakout_view:
            current_features[key] = copy.deepcopy(breakout_view.get(key))
    previous_features = record.get("latestPhaseFeatureSnapshot")
    inference = infer_market_phase_candidate(current_features, previous_features, record)
    candidate = inference["candidate"]
    reasons = inference["reasonCodes"]
    if item.get("dataQuality") == "PARTIAL":
        raw = item.setdefault("rawEvaluation", {})
        raw.update({
            "marketPhaseCandidate": candidate,
            "marketPhase": candidate,
            "marketPhaseReasonCodes": copy.deepcopy(reasons),
            "phaseConfirmationCount": int(record.get("pendingPhaseCount") or 0),
            "marketPhaseVersion": MARKET_PHASE_VERSION,
        })
        item.update({
            "marketPhaseCandidate": candidate,
            "marketPhase": record["latestMarketPhase"],
            "marketPhaseReasonCodes": copy.deepcopy(reasons),
            "phaseConfirmationCount": int(record.get("pendingPhaseCount") or 0),
            "marketPhaseVersion": MARKET_PHASE_VERSION,
            "marketPhaseChanged": False,
        })
        return False
    applied = apply_market_phase_candidate(record, candidate, reasons, entered_at)
    record["latestPhaseFeatureSnapshot"] = copy.deepcopy(current_features)
    item.update({
        "marketPhaseCandidate": applied["candidate"],
        "marketPhase": applied["phase"],
        "marketPhaseReasonCodes": copy.deepcopy(applied["reasonCodes"]),
        "phaseConfirmationCount": applied["confirmationCount"],
        "marketPhaseVersion": MARKET_PHASE_VERSION,
        "marketPhaseChanged": applied["changed"],
    })
    return applied["changed"]


def market_phase_lifecycle_view(record):
    migrate_market_phase_lifecycle(record)
    return {
        "marketPhaseVersion": record.get("marketPhaseVersion"),
        "initialMarketPhase": record.get("initialMarketPhase"),
        "latestMarketPhase": record.get("latestMarketPhase"),
        "latestMarketPhaseReasonCodes": copy.deepcopy(
            record.get("latestMarketPhaseReasonCodes", [])
        ),
        "phaseHistory": copy.deepcopy(record.get("phaseHistory", [])),
        "pendingPhaseCandidate": record.get("pendingPhaseCandidate"),
        "pendingPhaseCount": int(record.get("pendingPhaseCount") or 0),
    }


def _score_extremes_from_scores(scores):
    if not scores:
        return {
            "maxOpportunity": None,
            "maxSetupQuality": None,
            "minRisk": None,
            "maxRisk": None,
            "maxConfidence": None,
        }
    return {
        "maxOpportunity": scores.get("opportunity"),
        "maxSetupQuality": scores.get("setupQuality"),
        "minRisk": scores.get("risk"),
        "maxRisk": scores.get("risk"),
        "maxConfidence": scores.get("confidence"),
    }


def new_shadow_score_lifecycle(item):
    scores = normalize_shadow_scores(item.get("scores"))
    return {
        "shadowScoreVersion": item.get("scoreVersion", SHADOW_SCORE_VERSION),
        "initialScores": copy.deepcopy(scores),
        "latestScores": copy.deepcopy(scores),
        "scoreExtremes": _score_extremes_from_scores(scores),
    }


def migrate_shadow_score_lifecycle(record):
    snapshot_scores = normalize_shadow_scores(
        (record.get("initialSnapshot") or {}).get("scores")
    )
    initial = normalize_shadow_scores(record.get("initialScores")) or snapshot_scores
    latest = normalize_shadow_scores(record.get("latestScores")) or copy.deepcopy(initial)
    record.setdefault("shadowScoreVersion", SHADOW_SCORE_VERSION if initial else None)
    record["initialScores"] = initial
    record["latestScores"] = latest
    extremes = record.get("scoreExtremes")
    if not isinstance(extremes, dict):
        extremes = _score_extremes_from_scores(initial)
    defaults = _score_extremes_from_scores(initial)
    for key, value in defaults.items():
        extremes.setdefault(key, value)
    record["scoreExtremes"] = extremes
    return record


def _optional_extreme(function, *values):
    available = [value for value in values if value is not None]
    return function(available) if available else None


def merge_shadow_score_lifecycle(record, item):
    migrate_shadow_score_lifecycle(record)
    scores = normalize_shadow_scores(item.get("scores"))
    if not scores:
        return
    if not record.get("initialScores"):
        record["initialScores"] = copy.deepcopy(scores)
        record["scoreExtremes"] = _score_extremes_from_scores(scores)
    record["shadowScoreVersion"] = item.get("scoreVersion", SHADOW_SCORE_VERSION)
    record["latestScores"] = copy.deepcopy(scores)
    extremes = record["scoreExtremes"]
    extremes["maxOpportunity"] = _optional_extreme(
        max, extremes.get("maxOpportunity"), scores.get("opportunity")
    )
    extremes["maxSetupQuality"] = _optional_extreme(
        max, extremes.get("maxSetupQuality"), scores.get("setupQuality")
    )
    extremes["minRisk"] = _optional_extreme(
        min, extremes.get("minRisk"), scores.get("risk")
    )
    extremes["maxRisk"] = _optional_extreme(
        max, extremes.get("maxRisk"), scores.get("risk")
    )
    extremes["maxConfidence"] = _optional_extreme(
        max, extremes.get("maxConfidence"), scores.get("confidence")
    )


def shadow_score_lifecycle_view(record):
    migrate_shadow_score_lifecycle(record)
    return {
        "shadowScoreVersion": record.get("shadowScoreVersion"),
        "initialScores": copy.deepcopy(record.get("initialScores", {})),
        "latestScores": copy.deepcopy(record.get("latestScores", {})),
        "scoreExtremes": copy.deepcopy(record.get("scoreExtremes", {})),
    }


@dataclass(frozen=True)
class AnalysisContext:
    mode: str
    timezone_name: str
    requested_time_utc: datetime
    effective_time_utc: datetime
    requested_time_ms: int
    effective_time_ms: int
    server_time_ms: int

    def to_dict(self):
        return {
            "mode": self.mode,
            "timezone": self.timezone_name,
            "requestedTimeUtc": self.requested_time_utc.isoformat(timespec="seconds"),
            "effectiveTimeUtc": self.effective_time_utc.isoformat(timespec="seconds"),
            "requestedTimeMs": self.requested_time_ms,
            "effectiveTimeMs": self.effective_time_ms,
            "serverTimeMs": self.server_time_ms,
        }


@dataclass(frozen=True)
class BatchAnalysisContext:
    timezone_name: str
    requested_from_utc: datetime
    requested_to_utc: datetime
    effective_times_utc: tuple
    step_minutes: int
    server_time_ms: int

    def to_dict(self):
        return {"mode": BATCH_HISTORICAL_MODE, "timezone": self.timezone_name,
                "requestedFromUtc": self.requested_from_utc.isoformat(timespec="seconds"),
                "requestedToUtc": self.requested_to_utc.isoformat(timespec="seconds"),
                "effectiveFromUtc": self.effective_times_utc[0].isoformat(timespec="seconds"),
                "effectiveToUtc": self.effective_times_utc[-1].isoformat(timespec="seconds"),
                "stepMinutes": self.step_minutes, "pointCount": len(self.effective_times_utc),
                "serverTimeMs": self.server_time_ms}


def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(description="Binance Futures momentum tarayıcı")
    parser.add_argument("--at", help="Tarihsel analiz zamanı")
    parser.add_argument("--from", dest="from_time", help="Batch başlangıç zamanı")
    parser.add_argument("--to", dest="to_time", help="Batch bitiş zamanı")
    parser.add_argument("--step", help="Batch adımı (örn. 15m)")
    parser.add_argument("--resume", help="Yarım kalan batch run klasörü")
    parser.add_argument(
        "--dataset-id",
        help="Backtest veri setinin değişmez kimliği; verilmezse zaman aralığından türetilir.",
    )
    parser.add_argument(
        "--dataset-role",
        choices=DATASET_ROLES,
        help="Veri setinin deneydeki önceden ilan edilmiş rolü.",
    )
    parser.add_argument("--ticker-workers", type=int, help="Historical ticker worker sayısı")
    parser.add_argument("--funding-workers", type=int, help="Funding worker sayısı")
    parser.add_argument("--analysis-workers", type=int, help="Detailed analysis worker sayısı")
    parser.add_argument(
        "--post-entry-workers", type=int,
        help=(
            "Post-entry farklı-sembol fetch worker sayısı "
            f"(1..{MAX_POST_ENTRY_WORKERS})"
        ),
    )
    parser.add_argument(
        "--post-entry-cache-mode", choices=("off", "shadow", "safe"),
        default=None,
        help=(
            f"Stage-4 funding/spot cache modu; yeni run varsayılanı {POST_ENTRY_CACHE_DEFAULT_MODE} "
            "(PASSED attestation gerekir); eski doğrudan sorgu/karşılaştırma modu shadow"
        ),
    )
    parser.add_argument(
        "--first-touch-1m", action="store_const", const=True, default=None,
        help="Dört saatlik 1m yoldan simetrik yüzde 1/2/3 First-TP/SL etiketleri üret.",
    )
    parser.add_argument(
        "--post-entry-cache-attestation", default=None,
        help="safe Stage-4 cache modu için PASSED parity artifact yolu",
    )
    parser.add_argument(
        "--quota-mode", default=None,
        help="Kota modu: observe, fixed veya adaptive",
    )
    parser.add_argument(
        "--telemetry-mode", default=None,
        help="API telemetri modu: off, summary veya full-trace",
    )
    parser.add_argument(
        "--parallel-profile", default=None,
        help="Başlangıç/fixed profil: P0, P1, P2 veya P3",
    )
    parser.add_argument(
        "--profile-transition-points", type=int, default=None,
        help="Adaptive profil değerlendirme aralığı; Stage 20 için tam olarak 2",
    )
    parser.add_argument(
        "--benchmark-scope", default=None,
        help="SCAN_ONLY, EVALUATION_ONLY veya FULL_RUN",
    )
    parser.add_argument(
        "--evaluation-run", default=None,
        help="EVALUATION_ONLY için tamamlanmış batch run klasörü",
    )
    parser.add_argument("--timezone", default="Europe/Istanbul", help="Naive zaman girdisi için saat dilimi")
    return parser.parse_args(argv)


def build_historical_worker_config(ticker_workers=None, funding_workers=None,
                                   analysis_workers=None, metadata=None):
    metadata = metadata or {}
    values = {
        "ticker_workers": ticker_workers if ticker_workers is not None else metadata.get(
            "tickerWorkers", HISTORICAL_TICKER_WORKERS
        ),
        "funding_workers": funding_workers if funding_workers is not None else metadata.get(
            "fundingWorkers", FUNDING_WORKERS
        ),
        "analysis_workers": analysis_workers if analysis_workers is not None else metadata.get(
            "analysisWorkers", DETAILED_ANALYSIS_WORKERS
        ),
    }
    for name, value in values.items():
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_HISTORICAL_WORKERS:
            option = name.replace("_", "-")
            raise ValueError(
                f"--{option} 1 ile {MAX_HISTORICAL_WORKERS} arasında bir integer olmalıdır."
            )
    return HistoricalWorkerConfig(**values)


def parse_step_minutes(value):
    if not value or len(value) < 2 or value[-1] not in {"m", "h"}:
        raise ValueError("--step <number>m veya <number>h biçiminde olmalıdır.")
    try:
        amount = int(value[:-1])
    except ValueError as error:
        raise ValueError("Geçersiz --step değeri.") from error
    minutes = amount * (60 if value[-1] == "h" else 1)
    if amount <= 0 or minutes % 15:
        raise ValueError("--step pozitif ve 15 dakikanın tam katı olmalıdır.")
    return minutes


def build_batch_analysis_context(from_value, to_value, step_value, timezone_name, server_time_ms):
    if not from_value or not to_value or not step_value:
        raise ValueError("Batch modunda --from, --to ve --step zorunludur.")
    step_minutes = parse_step_minutes(step_value)
    requested_from = parse_requested_time(from_value, timezone_name)
    requested_to = parse_requested_time(to_value, timezone_name)
    if requested_from > requested_to:
        raise ValueError("--from, --to değerinden sonra olamaz.")
    start_ms, end_ms = floor_to_fifteen_minutes(int(requested_from.timestamp() * 1000)), floor_to_fifteen_minutes(int(requested_to.timestamp() * 1000))
    if start_ms > end_ms or end_ms > server_time_ms or server_time_ms - start_ms > MAX_HISTORICAL_AGE_DAYS * 86_400_000:
        raise ValueError("Batch tarih aralığı desteklenen geçmiş/güncel sınırlar içinde olmalıdır.")
    step_ms = step_minutes * 60_000
    times = tuple(datetime.fromtimestamp(time / 1000, timezone.utc) for time in range(start_ms, end_ms + 1, step_ms))
    if len(times) > MAX_BATCH_POINTS:
        raise ValueError(f"Batch {len(times)} point üretir; limit {MAX_BATCH_POINTS}.")
    return BatchAnalysisContext(timezone_name, requested_from, requested_to, times, step_minutes, server_time_ms)


def floor_to_fifteen_minutes(time_ms):
    return time_ms // 900_000 * 900_000


def parse_requested_time(value, timezone_name):
    try:
        requested = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError("--at değeri geçerli bir ISO-8601 tarih/saat olmalıdır.") from error
    try:
        input_timezone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"Geçersiz saat dilimi: {timezone_name}") from error
    if requested.tzinfo is None:
        requested = requested.replace(tzinfo=input_timezone)
    return requested.astimezone(timezone.utc)


def build_analysis_context(at_value, timezone_name, server_time_ms):
    server_time_utc = datetime.fromtimestamp(server_time_ms / 1000, timezone.utc)
    if at_value is None:
        effective_time_ms = floor_to_fifteen_minutes(server_time_ms)
        return AnalysisContext(
            LIVE_MODE, timezone_name, server_time_utc,
            datetime.fromtimestamp(effective_time_ms / 1000, timezone.utc),
            server_time_ms, effective_time_ms, server_time_ms,
        )
    requested_time_utc = parse_requested_time(at_value, timezone_name)
    requested_time_ms = int(requested_time_utc.timestamp() * 1000)
    effective_time_ms = floor_to_fifteen_minutes(requested_time_ms)
    if requested_time_ms > server_time_ms:
        raise ValueError("Tarihsel analiz zamanı Binance server time değerinden ileride olamaz.")
    if server_time_ms - effective_time_ms > MAX_HISTORICAL_AGE_DAYS * 86_400_000:
        raise ValueError("Tarihsel tam analiz yalnızca son 30 gün için destekleniyor.")
    return AnalysisContext(
        HISTORICAL_MODE, timezone_name, requested_time_utc,
        datetime.fromtimestamp(effective_time_ms / 1000, timezone.utc),
        requested_time_ms, effective_time_ms, server_time_ms,
    )


def print_analysis_context(analysis_context):
    print(f"Mod: {analysis_context.mode}")
    print(f"İstenen analiz zamanı (UTC): {analysis_context.requested_time_utc.isoformat(timespec='seconds')}")
    print(f"Efektif analiz zamanı (UTC): {analysis_context.effective_time_utc.isoformat(timespec='seconds')}")
    print(f"Girdi saat dilimi: {analysis_context.timezone_name}")


def directional_return_pct(signal_price, future_price, signal_direction):
    if signal_price <= 0:
        raise ValueError("signal_price sıfır veya negatif olamaz.")
    if signal_direction not in {LONG, SHORT}:
        raise ValueError(f"Geçersiz sinyal yönü: {signal_direction}")
    change = (future_price - signal_price) / signal_price * 100
    return change if signal_direction == LONG else -change


def outcome_summary(outcomes):
    evaluated = [item for item in outcomes.values() if item["status"] == OUTCOME_EVALUATED]
    positive = sum(item["isPositive"] is True for item in evaluated)
    return {
        "evaluatedHorizonCount": len(evaluated),
        "positiveHorizonCount": positive,
        "negativeOrFlatHorizonCount": len(evaluated) - positive,
        "pendingHorizonCount": sum(item["status"] == OUTCOME_PENDING for item in outcomes.values()),
    }


def create_outcome_contract(signal_candle_close_time_ms):
    signal_time_ms = signal_candle_close_time_ms + 1
    outcomes = {}
    for name, minutes in OUTCOME_HORIZONS_MINUTES.items():
        due_time_ms = signal_time_ms + minutes * 60_000
        outcomes[name] = {
            "horizonMinutes": minutes, "dueTimeMs": due_time_ms,
            "dueTimeUtc": datetime.fromtimestamp(due_time_ms / 1000, timezone.utc).isoformat(timespec="seconds"),
            "status": OUTCOME_PENDING, "price": None, "returnPct": None,
            "isPositive": None, "evaluatedAt": None,
        }
    excursions = {
        name: {"status": OUTCOME_PENDING, "mfePct": None, "maePct": None, "evaluatedAt": None}
        for name in OUTCOME_EXCURSION_HORIZONS_MINUTES
    }
    return {
        "signalDirection": LONG, "signalTimeMs": signal_time_ms,
        "signalTimeUtc": datetime.fromtimestamp(signal_time_ms / 1000, timezone.utc).isoformat(timespec="seconds"),
        "outcomes": outcomes, "excursions": excursions, "outcomeSummary": outcome_summary(outcomes),
    }


def _target_aware_structure_from_result(item, *, entry_price=None):
    entry_price = item.get("signalPrice") if entry_price is None else entry_price
    if (
        isinstance(entry_price, bool)
        or not isinstance(entry_price, (int, float))
        or not math.isfinite(float(entry_price))
        or float(entry_price) <= 0
    ):
        return None
    return build_target_aware_structure({
        "marketStructure": item.get("marketStructure"),
        "marketStructureStatus": item.get("marketStructureStatus"),
        "marketStructureQualityReasons": copy.deepcopy(
            item.get("marketStructureQualityReasons") or []
        ),
        "marketStructureError": item.get("marketStructureError"),
    }, entry_price=float(entry_price), direction=item.get("signalDirection") or LONG)


def _downside_target_aware_structure_from_result(item, *, entry_price=None):
    entry_price = item.get("signalPrice") if entry_price is None else entry_price
    if (
        isinstance(entry_price, bool)
        or not isinstance(entry_price, (int, float))
        or not math.isfinite(float(entry_price))
        or float(entry_price) <= 0
    ):
        return None
    return build_downside_target_aware_structure({
        "marketStructure": item.get("marketStructure"),
        "marketStructureStatus": item.get("marketStructureStatus"),
        "marketStructureQualityReasons": copy.deepcopy(
            item.get("marketStructureQualityReasons") or []
        ),
        "marketStructureError": item.get("marketStructureError"),
    }, entry_price=float(entry_price), direction=item.get("signalDirection") or LONG)


def build_initial_snapshot(item, model_metadata_ref=None):
    fields = (
        "signalStatus", "score", "legacyScore", "scores", "scoreDetails",
        "scoreVersion", "decisionScoreVersion", "setupType", "positioningScenario",
        "opportunityType", "opportunityTags", "opportunityReasonCodes",
        "classificationQuality", "opportunityClassificationVersion",
        "marketPhaseCandidate", "marketPhase", "marketPhaseReasonCodes",
        "phaseConfirmationCount", "marketPhaseVersion", "marketPhaseChanged",
        "scoreBreakdown",
        "atr14_1h",
        "normalizedMove1h", "relativeVolume15m", "breakoutCandleRvol15m",
        "openInterestChange1hPct", "oiNow", "oi15mAgo", "oi30mAgo",
        "oiReturn15m", "absOiReturn15m", "oiDirection", "oiAcceleration15",
        "takerBuyShare15mPct", "takerBuyShare1hPct",
        "cvdDeltaRatio1hPct", "fundingRatePct", "breakoutFreshness", "breakoutLevel",
        "breakoutAttempts", "breakoutObservationWindow",
        "initialVisibleBreakoutAttempt", "latestBreakoutAttempt",
        "initialBreakoutLevel", "latestBreakoutLevel", "initialSetupHolding",
        "latestBreakoutAttemptHolding", "breakoutAttemptCount", "retestCount",
        "spotConfirmation", "spotRvol15m", "spotDataAvailable",
        "spotPairAvailable", "spotObservationAvailable", "spotUnavailableReason",
        "spotContextState", "spotRvol15mNow", "spotRvol15m15mAgo",
        "futuresRvol15mNow", "futuresRvol15m15mAgo",
        "spotFuturesRvolSpread", "spotFuturesRvolSpreadDelta15",
        "trend1h", "labels", "warnings", "dataQuality",
        "marketStructure", "marketStructureStatus", "marketStructureQualityReasons",
        "marketStructureError", "marketStructureIntegrationVersion",
        "targetAwareStructure", "downsideTargetAwareStructure",
    )
    snapshot = copy.deepcopy({field: item.get(field) for field in fields})
    if "marketStructureResearch" in item:
        snapshot["marketStructureResearch"] = copy.deepcopy(
            item.get("marketStructureResearch")
        )
    elif "marketStructureResearchRef" in item:
        snapshot["marketStructureResearchRef"] = copy.deepcopy(
            item.get("marketStructureResearchRef")
        )
    ref_to_inline_field = {
        "marketStructurePayloadRef": "marketStructure",
        "targetAwareStructureRef": "targetAwareStructure",
        "downsideTargetAwareStructureRef": "downsideTargetAwareStructure",
    }
    for ref_field, inline_field in ref_to_inline_field.items():
        if ref_field in item:
            # The legacy snapshot projection initializes every pre-existing
            # field to null.  A compact record must not retain even that null
            # placeholder beside its content-addressed ref: mixed-form
            # detection is intentionally exact and fail-closed.
            snapshot.pop(inline_field, None)
            snapshot[ref_field] = copy.deepcopy(item.get(ref_field))
    # These additive consumer sidecars are persisted only when present.  This
    # keeps pre-PROD-4 snapshots byte-stable while ensuring a LONG suppression
    # never disappears from the durable canonical market episode.  None of the
    # fields changes canonical lifecycle or post-entry admission.
    for field in (
        "prod4FeatureContext", "prod4Evaluation", "longEligibility",
        "longSuppressionContext", "candidateVisibility",
        "reverseShortEligibility", "isolationInvariants",
        "marketStructureRolePolicy",
    ):
        if field in item:
            snapshot[field] = copy.deepcopy(item.get(field))
    target_aware = _target_aware_structure_from_result(item)
    if target_aware is not None:
        snapshot["targetAwareStructure"] = target_aware
    downside_target_aware = _downside_target_aware_structure_from_result(item)
    if downside_target_aware is not None:
        snapshot["downsideTargetAwareStructure"] = downside_target_aware
    persistent_market_structure = build_post_entry_market_structure_persistence({
        "marketStructure": item.get("marketStructure"),
        "marketStructureStatus": item.get("marketStructureStatus"),
        "marketStructureQualityReasons": copy.deepcopy(
            item.get("marketStructureQualityReasons") or []
        ),
        "marketStructureError": item.get("marketStructureError"),
    })
    if persistent_market_structure is not None:
        snapshot["marketStructure"] = persistent_market_structure
    snapshot["modelMetadataRef"] = build_initial_snapshot_model_metadata_ref(
        item, model_metadata_ref
    )
    return snapshot


def build_persistent_historical_result(item, *, entry_price=None):
    """Bound timeline/lifecycle storage without changing scanner features."""
    output = copy.deepcopy(item)
    target_aware = _target_aware_structure_from_result(
        item, entry_price=entry_price
    )
    if target_aware is not None:
        output["targetAwareStructure"] = target_aware
    downside_target_aware = _downside_target_aware_structure_from_result(
        item, entry_price=entry_price
    )
    if downside_target_aware is not None:
        output["downsideTargetAwareStructure"] = downside_target_aware
    persistent = build_post_entry_market_structure_persistence({
        "marketStructure": item.get("marketStructure"),
        "marketStructureStatus": item.get("marketStructureStatus"),
        "marketStructureQualityReasons": copy.deepcopy(
            item.get("marketStructureQualityReasons") or []
        ),
        "marketStructureError": item.get("marketStructureError"),
    })
    if persistent is not None:
        output["marketStructure"] = persistent
    return output


def empty_breakout_lifecycle_tracking():
    return {
        "initialBreakoutAttempt": {},
        "latestBreakoutAttempt": {},
        "breakoutAttemptHistory": [],
        "initialBreakoutLevel": None,
        "latestBreakoutLevel": None,
        "initialSetupHolding": False,
        "latestBreakoutAttemptHolding": False,
        "breakoutAttemptCount": 0,
        "retestCount": 0,
        "lastBreakoutObservationCloseTime": None,
        "breakoutTrackingQuality": BREAKOUT_TRACKING_COMPLETE,
        "breakoutObservationGapDetected": False,
    }


def new_breakout_lifecycle_tracking(item):
    """Initialize tracking without claiming COMPLETE coverage for a PARTIAL first sighting."""
    tracking = empty_breakout_lifecycle_tracking()
    if item.get("dataQuality") == "PARTIAL":
        tracking["breakoutTrackingQuality"] = BREAKOUT_TRACKING_GAP
    return tracking


def _breakout_attempt_sort_key(attempt):
    return (
        int(attempt.get("breakoutCandleOpenTime", 0)),
        str(attempt.get("attemptId", "")),
    )


def _normalize_breakout_attempt(attempt):
    if not isinstance(attempt, dict) or not attempt.get("attemptId"):
        return None
    normalized = copy.deepcopy(attempt)
    normalized["level"] = float(normalized["level"])
    normalized["breakoutCandleOpenTime"] = int(normalized["breakoutCandleOpenTime"])
    normalized["breakoutCandleCloseTime"] = int(normalized["breakoutCandleCloseTime"])
    normalized["barsSinceBreakout"] = int(normalized.get("barsSinceBreakout", 0))
    normalized["status"] = (
        BREAKOUT_ATTEMPT_FAILED
        if normalized.get("status") == BREAKOUT_ATTEMPT_FAILED
        else BREAKOUT_ATTEMPT_HOLDING
    )
    failure_time = normalized.get("firstFailureTime")
    normalized["firstFailureTime"] = int(failure_time) if failure_time is not None else None
    retest_times = sorted({
        int(value) for value in normalized.get("retestCandleCloseTimes", [])
    })
    normalized["retestCandleCloseTimes"] = retest_times
    normalized["retestCount"] = len(retest_times)
    return normalized


def _refresh_breakout_lifecycle_convenience(record):
    history = record.setdefault("breakoutAttemptHistory", [])
    history.sort(key=_breakout_attempt_sort_key)
    initial = record.get("initialBreakoutAttempt") or {}
    latest = copy.deepcopy(history[-1]) if history else {}
    record["latestBreakoutAttempt"] = latest
    record["initialBreakoutLevel"] = initial.get("level")
    record["latestBreakoutLevel"] = latest.get("level")
    initial_current = next(
        (
            attempt for attempt in history
            if attempt.get("attemptId") == initial.get("attemptId")
        ),
        initial,
    )
    record["initialSetupHolding"] = bool(
        initial_current
        and initial_current.get("status") == BREAKOUT_ATTEMPT_HOLDING
    )
    record["latestBreakoutAttemptHolding"] = bool(
        latest and latest.get("status") == BREAKOUT_ATTEMPT_HOLDING
    )
    record["breakoutAttemptCount"] = len(history)
    record["retestCount"] = int(latest.get("retestCount", 0)) if latest else 0


def migrate_breakout_lifecycle_tracking(record):
    defaults = empty_breakout_lifecycle_tracking()
    had_observation_cursor = "lastBreakoutObservationCloseTime" in record
    for key, value in defaults.items():
        record.setdefault(key, copy.deepcopy(value))
    if not had_observation_cursor:
        record["breakoutTrackingQuality"] = BREAKOUT_TRACKING_UNKNOWN_LEGACY
        record["breakoutObservationGapDetected"] = False
    normalized_history = []
    seen_ids = set()
    for attempt in record.get("breakoutAttemptHistory", []):
        normalized = _normalize_breakout_attempt(attempt)
        if normalized is None or normalized["attemptId"] in seen_ids:
            continue
        seen_ids.add(normalized["attemptId"])
        normalized_history.append(normalized)
    record["breakoutAttemptHistory"] = normalized_history
    if record.get("initialBreakoutAttempt"):
        initial = _normalize_breakout_attempt(record["initialBreakoutAttempt"])
        record["initialBreakoutAttempt"] = initial or {}
    if record.get("latestBreakoutAttempt"):
        latest = _normalize_breakout_attempt(record["latestBreakoutAttempt"])
        record["latestBreakoutAttempt"] = latest or {}
    _refresh_breakout_lifecycle_convenience(record)
    return record


def _normalize_breakout_observation_window(observation_window):
    normalized_by_close_time = {}
    for raw in observation_window or []:
        if not isinstance(raw, dict):
            continue
        try:
            observation = {
                "openTime": int(raw["openTime"]),
                "closeTime": int(raw["closeTime"]),
                "low": float(raw["low"]),
                "close": float(raw["close"]),
            }
        except (KeyError, TypeError, ValueError):
            continue
        normalized_by_close_time[observation["closeTime"]] = observation
    return [
        normalized_by_close_time[close_time]
        for close_time in sorted(normalized_by_close_time)
    ]


def _observation_sequence_has_gap(observations):
    return any(
        current["closeTime"] - previous["closeTime"] > FIFTEEN_MINUTES_MS
        for previous, current in zip(observations, observations[1:])
    )


def _update_existing_attempts_from_observations(record, observation_window):
    observations = _normalize_breakout_observation_window(observation_window)
    if not observations:
        if record.get("breakoutAttemptHistory"):
            record["breakoutObservationGapDetected"] = True
            if record.get("breakoutTrackingQuality") != BREAKOUT_TRACKING_UNKNOWN_LEGACY:
                record["breakoutTrackingQuality"] = BREAKOUT_TRACKING_GAP
        return

    cursor = record.get("lastBreakoutObservationCloseTime")
    new_observations = [
        observation for observation in observations
        if cursor is None or observation["closeTime"] > int(cursor)
    ]
    gap_detected = _observation_sequence_has_gap(new_observations)
    if cursor is not None and new_observations:
        expected_next_close = int(cursor) + FIFTEEN_MINUTES_MS
        if new_observations[0]["closeTime"] > expected_next_close:
            gap_detected = True

    for observation in new_observations:
        for attempt in record.get("breakoutAttemptHistory", []):
            if attempt.get("status") != BREAKOUT_ATTEMPT_HOLDING:
                continue
            if observation["closeTime"] <= int(attempt["breakoutCandleCloseTime"]):
                continue
            level = float(attempt["level"])
            if observation["close"] <= level:
                attempt["status"] = BREAKOUT_ATTEMPT_FAILED
                if attempt.get("firstFailureTime") is None:
                    attempt["firstFailureTime"] = observation["closeTime"]
                continue
            if observation["low"] <= level < observation["close"]:
                retest_times = set(attempt.get("retestCandleCloseTimes", []))
                retest_times.add(observation["closeTime"])
                attempt["retestCandleCloseTimes"] = sorted(retest_times)
                attempt["retestCount"] = len(retest_times)

    latest_observation_close_time = observations[-1]["closeTime"]
    if cursor is None or latest_observation_close_time > int(cursor):
        record["lastBreakoutObservationCloseTime"] = latest_observation_close_time

    if gap_detected:
        record["breakoutObservationGapDetected"] = True
        if record.get("breakoutTrackingQuality") != BREAKOUT_TRACKING_UNKNOWN_LEGACY:
            record["breakoutTrackingQuality"] = BREAKOUT_TRACKING_GAP
    elif record.get("breakoutTrackingQuality") not in {
        BREAKOUT_TRACKING_GAP,
        BREAKOUT_TRACKING_UNKNOWN_LEGACY,
    }:
        record["breakoutTrackingQuality"] = BREAKOUT_TRACKING_COMPLETE


def merge_breakout_lifecycle_tracking(record, item):
    """Merge trusted observations and snapshot attempts without duplicates."""
    migrate_breakout_lifecycle_tracking(record)
    if item.get("dataQuality") == "PARTIAL":
        return record

    # First advance already-known lifecycle attempts through every newly observed
    # candle. Only then merge detector-visible attempts from the current snapshot.
    _update_existing_attempts_from_observations(
        record, item.get("breakoutObservationWindow", [])
    )

    history = record["breakoutAttemptHistory"]
    existing_by_id = {
        attempt["attemptId"]: attempt for attempt in history
        if attempt.get("attemptId")
    }
    for raw_attempt in item.get("breakoutAttempts", []):
        attempt = _normalize_breakout_attempt(raw_attempt)
        if attempt is None:
            continue
        existing = existing_by_id.get(attempt["attemptId"])
        if existing is None:
            history.append(attempt)
            existing_by_id[attempt["attemptId"]] = attempt
            continue
        existing["barsSinceBreakout"] = max(
            int(existing.get("barsSinceBreakout", 0)),
            int(attempt.get("barsSinceBreakout", 0)),
        )
        retest_times = sorted(set(existing.get("retestCandleCloseTimes", [])) | set(
            attempt.get("retestCandleCloseTimes", [])
        ))
        existing["retestCandleCloseTimes"] = retest_times
        existing["retestCount"] = len(retest_times)
        if attempt.get("status") == BREAKOUT_ATTEMPT_FAILED:
            existing["status"] = BREAKOUT_ATTEMPT_FAILED
            failure_times = [
                value for value in (
                    existing.get("firstFailureTime"), attempt.get("firstFailureTime")
                )
                if value is not None
            ]
            existing["firstFailureTime"] = min(failure_times) if failure_times else None
    history.sort(key=_breakout_attempt_sort_key)
    if not record.get("initialBreakoutAttempt") and history:
        record["initialBreakoutAttempt"] = copy.deepcopy(history[0])
    _refresh_breakout_lifecycle_convenience(record)
    return record


def breakout_lifecycle_view(record):
    migrate_breakout_lifecycle_tracking(record)
    return copy.deepcopy({
        key: record[key] for key in (
            "initialBreakoutAttempt", "latestBreakoutAttempt",
            "breakoutAttemptHistory", "initialBreakoutLevel",
            "latestBreakoutLevel", "initialSetupHolding",
            "latestBreakoutAttemptHolding", "breakoutAttemptCount",
            "retestCount", "lastBreakoutObservationCloseTime",
            "breakoutTrackingQuality", "breakoutObservationGapDetected",
        )
    })


def directional_excursion_pct(signal_price, candles, signal_direction):
    if signal_price <= 0:
        raise ValueError("signal_price sıfır veya negatif olamaz.")
    if signal_direction not in {LONG, SHORT}:
        raise ValueError(f"Geçersiz sinyal yönü: {signal_direction}")
    highest_high = max(float(candle[2]) for candle in candles)
    lowest_low = min(float(candle[3]) for candle in candles)
    if signal_direction == LONG:
        mfe = (highest_high - signal_price) / signal_price * 100
        mae = (lowest_low - signal_price) / signal_price * 100
    else:
        mfe = (signal_price - lowest_low) / signal_price * 100
        mae = (signal_price - highest_high) / signal_price * 100
    return max(0, mfe), min(0, mae)


def evaluate_outcome_fields(record, candles_by_due_time, evaluation_cutoff_ms, evaluated_at):
    evaluated_horizons = 0
    signal_price = record.get("referencePrice", record.get("signalPrice"))
    if not isinstance(signal_price, (int, float)) or signal_price <= 0:
        raise ValueError("Outcome reference price sıfır veya negatif olamaz.")
    signal_direction = record["signalDirection"]
    for outcome in record.get("outcomes", {}).values():
        if outcome.get("status") != OUTCOME_PENDING or outcome["dueTimeMs"] > evaluation_cutoff_ms:
            continue
        source_candle = candles_by_due_time.get(outcome["dueTimeMs"])
        if source_candle is None:
            continue
        outcome_price = float(source_candle[4])
        return_pct = directional_return_pct(signal_price, outcome_price, signal_direction)
        outcome.update({
            "status": OUTCOME_EVALUATED,
            "price": outcome_price,
            "returnPct": return_pct,
            "isPositive": return_pct > 0,
            "evaluatedAt": evaluated_at,
            "sourceCandleOpenTime": int(source_candle[0]),
            "sourceCandleCloseTime": int(source_candle[6]),
        })
        evaluated_horizons += 1
    for name, minutes in OUTCOME_EXCURSION_HORIZONS_MINUTES.items():
        excursion = record.get("excursions", {}).get(name)
        due_time_ms = record["signalTimeMs"] + minutes * 60_000
        if not excursion or excursion.get("status") != OUTCOME_PENDING or due_time_ms > evaluation_cutoff_ms:
            continue
        required_due_times = [
            record["signalTimeMs"] + step * FIFTEEN_MINUTES_MS
            for step in range(1, minutes // (FIFTEEN_MINUTES_MS // 60_000) + 1)
        ]
        excursion_candles = [candles_by_due_time.get(due_time) for due_time in required_due_times]
        if any(candle is None for candle in excursion_candles):
            continue
        mfe_pct, mae_pct = directional_excursion_pct(signal_price, excursion_candles, signal_direction)
        excursion.update({
            "status": OUTCOME_EVALUATED,
            "mfePct": mfe_pct,
            "maePct": mae_pct,
            "evaluatedAt": evaluated_at,
            "candleCount": len(excursion_candles),
        })
    record["outcomeSummary"] = outcome_summary(record["outcomes"])
    statuses = [outcome["status"] for outcome in record["outcomes"].values()]
    statuses.extend(excursion["status"] for excursion in record["excursions"].values())
    record["outcomeTrackingStatus"] = "COMPLETED" if statuses and all(
        status == OUTCOME_EVALUATED for status in statuses
    ) else OUTCOME_PENDING
    return evaluated_horizons


def get_session():
    if not hasattr(THREAD_LOCAL, "session"):
        session = requests.Session()
        adapter = HTTPAdapter(
            pool_connections=MAX_HISTORICAL_WORKERS,
            pool_maxsize=MAX_HISTORICAL_WORKERS,
            max_retries=0,
        )
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        THREAD_LOCAL.session = session
    return THREAD_LOCAL.session


def endpoint_semaphore(base_url, path):
    """Backward-compatible static semaphore lookup used by legacy tests."""
    if path == "/fapi/v1/klines":
        return KLINE_SEMAPHORE
    if path in {"/fapi/v1/fundingRate", "/fapi/v1/fundingInfo"}:
        return FUNDING_SEMAPHORE
    if path == "/futures/data/openInterestHist":
        return OI_SEMAPHORE
    if base_url == SPOT_BASE_URL and path == "/api/v3/klines":
        return SPOT_SEMAPHORE
    return None


@contextmanager
def endpoint_request_slot(base_url, path):
    """Acquire the active run limiter and expose queue/concurrency telemetry."""
    registry = ACTIVE_ENDPOINT_LIMITERS
    stage = getattr(THREAD_LOCAL, "request_stage", None)
    if registry is not None:
        with registry.slot(
            base_url=base_url, path=path, request_stage=stage
        ) as info:
            yield info
        return
    limiter = endpoint_semaphore(base_url, path)
    started = time.monotonic()
    if limiter is not None:
        limiter.acquire()
    try:
        yield EndpointConcurrencyRegistry.SlotInfo(
            queue_wait_ms=max(0.0, (time.monotonic() - started) * 1000.0),
            concurrency_at_request=1,
        )
    finally:
        if limiter is not None:
            limiter.release()


@contextmanager
def request_stage_scope(stage):
    previous = getattr(THREAD_LOCAL, "request_stage", None)
    THREAD_LOCAL.request_stage = str(stage)
    try:
        with request_stage(str(stage)):
            if ACTIVE_RATE_LIMIT_TELEMETRY is not None:
                ACTIVE_RATE_LIMIT_TELEMETRY.set_runtime_context(stage=str(stage))
            yield
    finally:
        if previous is None:
            try:
                delattr(THREAD_LOCAL, "request_stage")
            except AttributeError:
                pass
        else:
            THREAD_LOCAL.request_stage = previous
            if ACTIVE_RATE_LIMIT_TELEMETRY is not None:
                ACTIVE_RATE_LIMIT_TELEMETRY.set_runtime_context(stage=str(previous))


def run_in_request_stage(stage, function, *args, **kwargs):
    with request_stage_scope(stage):
        return function(*args, **kwargs)


@contextmanager
def controlled_thread_pool(max_workers, thread_name_prefix):
    executor = ThreadPoolExecutor(
        max_workers=max_workers, thread_name_prefix=thread_name_prefix
    )
    try:
        yield executor
    except BaseException:
        executor.shutdown(wait=True, cancel_futures=True)
        raise
    else:
        executor.shutdown(wait=True)


def record_logical_request(path, params):
    metrics = ACTIVE_REQUEST_METRICS
    if metrics is None:
        return
    params = params or {}
    if path == "/fapi/v1/klines":
        # 5m research requests also carry startTime; classify by interval first
        # so Universal/Micro traffic cannot inflate the 15m history fallback.
        if params.get("interval") == "1m":
            metrics.increment("futures1mRequestCount")
        elif params.get("interval") == "5m":
            metrics.increment("futures5mRequestCount")
        elif "startTime" in params:
            metrics.increment("outcomeRequestCount")
        elif params.get("interval") == "1h":
            metrics.increment("historicalTickerRequestCount")
        elif params.get("interval") == "15m":
            metrics.increment("futures15mRequestCount")
    elif path == "/fapi/v1/fundingRate":
        metrics.increment("fundingRequestCount")
    elif path == "/futures/data/openInterestHist":
        metrics.increment("openInterestRequestCount")
    elif path == "/api/v3/klines":
        metrics.increment("spotKlineRequestCount")


def _response_size_bytes(response):
    if response is None:
        return 0
    content = getattr(response, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return len(content)
    headers = getattr(response, "headers", {}) or {}
    try:
        return int(headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        return 0


def get_json(base_url, path, params=None):
    global DISCOVERED_FUTURES_WEIGHT_LIMIT_1M
    cancellation_token = ACTIVE_REQUEST_CANCELLATION_TOKEN
    if cancellation_token is not None:
        cancellation_token.raise_if_cancelled()
    record_logical_request(path, params)
    telemetry = ACTIVE_RATE_LIMIT_TELEMETRY
    trace = (
        telemetry.begin_request(
            base_url, path, params,
            stage=getattr(THREAD_LOCAL, "request_stage", None),
            profile=ACTIVE_PARALLEL_PROFILE_NAME,
        )
        if telemetry is not None else None
    )
    last_error = None
    try:
        for attempt in range(MAX_RETRIES):
            if cancellation_token is not None:
                cancellation_token.raise_if_cancelled()
            response = None
            wait_seconds = 1 + attempt
            quota_wait_ms = 0.0
            reservation = None
            try:
                if telemetry is not None and trace is not None:
                    reservation = telemetry.acquire_capacity_reservation(
                        trace,
                        cancellation_check=(
                            cancellation_token.raise_if_cancelled
                            if cancellation_token is not None else None
                        ),
                    )
                    quota_wait_ms = reservation.queue_wait_ms
                with endpoint_request_slot(base_url, path) as slot_info:
                    if cancellation_token is not None:
                        cancellation_token.raise_if_cancelled()
                    request_started = time.monotonic()
                    if telemetry is not None and trace is not None:
                        telemetry.begin_attempt(
                            trace,
                            admission_wait=False,
                            reservation=reservation,
                            mark_sent=False,
                        )
                        # The special-quota reservation becomes a sent rolling-window
                        # entry immediately before the network attempt begins.
                        telemetry.mark_attempt_sent(trace)
                    try:
                        response = get_session().get(
                            f"{base_url}{path}", params=params,
                            timeout=REQUEST_TIMEOUT_SECONDS,
                        )
                    except BaseException as request_error:
                        if telemetry is not None and trace is not None:
                            telemetry.record_attempt_result(
                                trace,
                                latency_ms=(time.monotonic() - request_started) * 1000.0,
                                queue_wait_ms=quota_wait_ms + slot_info.queue_wait_ms,
                                concurrency_at_request=slot_info.concurrency_at_request,
                                error=request_error,
                            )
                        raise
                    if telemetry is not None and trace is not None:
                        telemetry.record_attempt_result(
                            trace,
                            http_status=getattr(response, "status_code", None),
                            headers=getattr(response, "headers", None),
                            latency_ms=(time.monotonic() - request_started) * 1000.0,
                            queue_wait_ms=quota_wait_ms + slot_info.queue_wait_ms,
                            concurrency_at_request=slot_info.concurrency_at_request,
                            response_bytes=_response_size_bytes(response),
                        )
                if response.status_code == 418:
                    raise QuotaEmergencyError(
                        "Binance HTTP 418 döndürdü; kota probe durduruldu."
                    )
                if response.status_code == 429:
                    if ACTIVE_REQUEST_METRICS is not None:
                        ACTIVE_REQUEST_METRICS.increment("rateLimitCount")
                    retry_after = (getattr(response, "headers", {}) or {}).get(
                        "Retry-After"
                    )
                    try:
                        wait_seconds = (
                            float(retry_after) if retry_after else 1 + attempt
                        )
                    except (TypeError, ValueError):
                        wait_seconds = 1 + attempt
                    last_error = "HTTP 429 (tekrar denenecek)"
                elif 500 <= response.status_code < 600:
                    last_error = f"HTTP {response.status_code} (sunucu hatası)"
                else:
                    response.raise_for_status()
                    payload = response.json()
                    if path == "/fapi/v1/exchangeInfo" and isinstance(payload, dict):
                        try:
                            discovered_limit = discover_futures_request_weight_limit(
                                payload
                            )
                        except (KeyError, TypeError, ValueError, RuntimeError):
                            pass
                        else:
                            DISCOVERED_FUTURES_WEIGHT_LIMIT_1M = discovered_limit
                            if telemetry is not None:
                                telemetry.set_general_weight_limit_1m(
                                    discovered_limit
                                )
                    return payload
            except QuotaEmergencyError:
                raise
            except (requests.RequestException, ValueError) as error:
                if telemetry is not None and trace is not None:
                    telemetry.cancel_current_attempt(trace)
                last_error = str(error)
            if attempt < MAX_RETRIES - 1:
                if cancellation_token is not None:
                    cancellation_token.raise_if_cancelled()
                if ACTIVE_REQUEST_METRICS is not None:
                    ACTIVE_REQUEST_METRICS.increment("retryCount")
                if telemetry is not None:
                    telemetry.record_retry(
                        trace=trace, retry_after_seconds=wait_seconds
                    )
                details = " ".join(
                    f"{key}={params[key]}" for key in ("symbol", "interval")
                    if params and key in params
                )
                retry_label = str(last_error).split(" (", 1)[0]
                print(
                    f"[retry] {path} {retry_label}, attempt {attempt + 2}/{MAX_RETRIES}, "
                    f"wait {wait_seconds:.1f}s"
                    + (f" ({details})" if details else ""),
                    file=sys.stderr,
                )
                time.sleep(wait_seconds)
        raise RuntimeError(
            f"{path} isteği {MAX_RETRIES} denemede başarısız oldu: {last_error}"
        )
    finally:
        if telemetry is not None and trace is not None:
            telemetry.finish_request(trace)


def get_server_time():
    return int(get_json(FUTURES_BASE_URL, "/fapi/v1/time")["serverTime"])


def get_exchange_symbols():
    return get_json(FUTURES_BASE_URL, "/fapi/v1/exchangeInfo")["symbols"]


def get_active_symbols():
    return active_symbols_from_catalog(get_exchange_symbols())


def active_symbols_from_catalog(catalog):
    return {
        item["symbol"] for item in catalog
        if item.get("status") == "TRADING"
        and item.get("contractType") == "PERPETUAL"
        and item.get("quoteAsset") == "USDT"
        and item.get("marginAsset") == "USDT"
        and item.get("symbol") not in EXCLUDED_FUTURES_SYMBOLS
    }


def get_historical_symbols(effective_time_ms):
    return historical_symbols_from_catalog(get_exchange_symbols(), effective_time_ms)


def historical_symbols_from_catalog(catalog, effective_time_ms):
    return {
        item["symbol"] for item in catalog
        if item.get("contractType") == "PERPETUAL"
        and item.get("quoteAsset") == "USDT"
        and item.get("marginAsset") == "USDT"
        and item.get("symbol") not in EXCLUDED_FUTURES_SYMBOLS
        and int(item.get("onboardDate", 0)) <= effective_time_ms
        and (not item.get("deliveryDate") or effective_time_ms < int(item["deliveryDate"]))
    }


def get_spot_symbols():
    data = get_json(SPOT_BASE_URL, "/api/v3/exchangeInfo")
    return {
        item["symbol"] for item in data["symbols"]
        if item.get("status") == "TRADING" and item.get("quoteAsset") == "USDT"
    }


def get_all_tickers():
    return get_json(FUTURES_BASE_URL, "/fapi/v1/ticker/24hr")


def get_all_funding_rates():
    data = get_json(FUTURES_BASE_URL, "/fapi/v1/premiumIndex")
    return {item["symbol"]: item for item in data}


def get_futures_klines(symbol, interval, limit, cutoff_time_ms, historical=False):
    if historical and ACTIVE_HISTORICAL_CANDLE_CACHE is not None:
        cached = ACTIVE_HISTORICAL_CANDLE_CACHE.get(
            symbol, interval, limit, cutoff_time_ms
        )
        if cached is not None:
            return cached
    params = {
        "symbol": symbol, "interval": interval, "limit": limit,
    }
    if historical:
        params["endTime"] = cutoff_time_ms
    data = get_json(FUTURES_BASE_URL, "/fapi/v1/klines", params)
    return [candle for candle in data if int(candle[6]) < cutoff_time_ms]


def get_market_structure_candle_range(
    symbol, interval, start_time_ms, end_time_ms, *,
    page_limit=MARKET_STRUCTURE_BACKTEST_PAGE_LIMIT,
):
    """Fetch one exact closed-candle range with deterministic pagination."""
    interval_ms_by_name = {
        "15m": 15 * 60_000,
        "1h": 60 * 60_000,
        "4h": 4 * 60 * 60_000,
    }
    if interval not in interval_ms_by_name:
        raise ValueError("MarketStructure range timeframe geçersiz.")
    if type(page_limit) is not int or not 1 <= page_limit <= 1500:
        raise ValueError("MarketStructure range page limit geçersiz.")
    start_time_ms, end_time_ms = int(start_time_ms), int(end_time_ms)
    if start_time_ms < 0 or end_time_ms <= start_time_ms:
        raise ValueError("MarketStructure range aralığı geçersiz.")
    interval_ms = interval_ms_by_name[interval]
    cursor = start_time_ms
    by_open_time = {}
    while cursor < end_time_ms:
        batch = get_json(FUTURES_BASE_URL, "/fapi/v1/klines", {
            "symbol": symbol,
            "interval": interval,
            "startTime": cursor,
            "endTime": end_time_ms - 1,
            "limit": page_limit,
        })
        if not isinstance(batch, list):
            raise TypeError("MarketStructure range kline yanıtı list olmalıdır.")
        for candle in batch:
            open_time, close_time = int(candle[0]), int(candle[6])
            if start_time_ms <= open_time and close_time < end_time_ms:
                by_open_time[open_time] = candle
        if not batch:
            break
        next_cursor = max(int(candle[0]) for candle in batch) + interval_ms
        if next_cursor <= cursor:
            raise RuntimeError("MarketStructure range pagination ilerlemedi.")
        cursor = next_cursor
        if len(batch) < page_limit:
            break
    return [by_open_time[key] for key in sorted(by_open_time)]


def _load_historical_base_candles(symbol, interval, start_time_ms, end_time_ms):
    interval_ms = {"15m": 900_000, "1h": 3_600_000}[interval]
    page_limit = min(499, max(1, (end_time_ms - start_time_ms) // interval_ms))
    return get_market_structure_candle_range(
        symbol, interval, start_time_ms, end_time_ms, page_limit=page_limit,
    )


def _market_structure_acquisition_record(
    *, timeframe, requested_start_ms, requested_end_ms, candles,
    status, source, error=None,
):
    """Describe acquisition independently from lifecycle coverage policy."""
    actual_starts = []
    actual_ends = []
    for candle in candles:
        try:
            actual_starts.append(int(candle[0]))
            actual_ends.append(int(candle[6]) + 1)
        except (IndexError, TypeError, ValueError):
            # Coverage validation owns malformed-row classification. Acquisition
            # metadata must never be able to break the production path.
            continue
    return {
        "timeframe": str(timeframe),
        "requestedStartMs": (
            None if requested_start_ms is None else int(requested_start_ms)
        ),
        "requestedEndMs": int(requested_end_ms),
        "actualStartMs": min(actual_starts) if actual_starts else None,
        "actualEndMs": max(actual_ends) if actual_ends else None,
        "returnedBarCount": len(actual_starts),
        "status": str(status),
        "source": str(source),
        "error": error,
    }


def _market_structure_research_acquisition_start(
    policy_start_ms, listing_start_ms, interval_ms,
):
    """Resolve an acquisition grid without losing the first listing candle."""
    policy_start_ms = max(0, int(policy_start_ms))
    if listing_start_ms is None:
        return policy_start_ms
    listing_start_ms = max(0, int(listing_start_ms))
    if listing_start_ms < policy_start_ms:
        return policy_start_ms
    return listing_start_ms - listing_start_ms % int(interval_ms)


def get_market_structure_backtest_history(
    symbol, start_time_ms, end_time_ms, listing_start_ms=None,
    research_config=MARKET_STRUCTURE_RESEARCH_CONFIG,
):
    """Fetch one fixed warm-up history; callers slice it causally per point."""
    start_time_ms, end_time_ms = int(start_time_ms), int(end_time_ms)
    if start_time_ms < 0 or end_time_ms <= start_time_ms:
        raise ValueError("MarketStructure backtest history aralığı geçersiz.")

    candles_15m = get_market_structure_candle_range(
        symbol, "15m", start_time_ms, end_time_ms
    )
    # Legacy 1h acquisition is always independent of research acquisition.
    # Enabling research therefore cannot replace or weaken the production feed.
    candles_1h = get_market_structure_candle_range(
        symbol, "1h", start_time_ms, end_time_ms
    )
    research_15m = list(candles_15m)
    research_1h = list(candles_1h)
    candles_4h = []
    research_acquisition_starts = None
    research_acquisition = None
    research_history_errors = {}
    if research_config.extended_history_enabled:
        coverage_history_requested = bool(
            research_config.historical_structure_context_enabled
            or research_config.macro_structure_memory_enabled
        )
        listing_start_ms = (
            None if listing_start_ms is None else int(listing_start_ms)
        )
        earliest_analysis_ms = min(
            end_time_ms,
            start_time_ms + MARKET_STRUCTURE_BACKTEST_WARMUP_DAYS * 86_400_000,
        )
        policy_15m_start = max(
            0,
            earliest_analysis_ms
            - research_config.recent_structure_lookback_days * 86_400_000,
        )
        policy_1h_start = max(
            0,
            earliest_analysis_ms
            - research_config.extended_1h_lookback_days * 86_400_000,
        )
        research_15m_start = _market_structure_research_acquisition_start(
            policy_15m_start, listing_start_ms, 15 * 60_000,
        )
        research_1h_start = _market_structure_research_acquisition_start(
            policy_1h_start, listing_start_ms, 60 * 60_000,
        )
        research_4h_start = (
            _market_structure_research_acquisition_start(
                0, listing_start_ms, 4 * 60 * 60_000,
            )
        )
        acquisition_ranges = []
        if coverage_history_requested:
            acquisition_ranges.append(("15m", research_15m_start))
        acquisition_ranges.append(("1h", research_1h_start))
        if coverage_history_requested:
            acquisition_ranges.append(("4h", research_4h_start))
        research_acquisition_starts = dict(acquisition_ranges)
        research_acquisition = {}
        for timeframe, range_start in acquisition_ranges:
            try:
                loaded = (
                    MARKET_STRUCTURE_HISTORICAL_CANDLE_CACHE
                    .get_or_load_incremental(
                        symbol, timeframe, range_start, end_time_ms,
                        lambda gap_start, gap_end, timeframe=timeframe: (
                            get_market_structure_candle_range(
                                symbol, timeframe, gap_start, gap_end
                            )
                        ),
                    )
                )
                if timeframe == "15m":
                    research_15m = loaded
                elif timeframe == "1h":
                    research_1h = loaded
                else:
                    candles_4h = loaded
                research_acquisition[timeframe] = (
                    _market_structure_acquisition_record(
                        timeframe=timeframe,
                        requested_start_ms=range_start,
                        requested_end_ms=end_time_ms,
                        candles=loaded,
                        status="AVAILABLE",
                        source="EXTENDED_RANGE_CACHE",
                    )
                )
            except QuotaEmergencyError:
                raise
            except Exception as error:
                error_text = (
                    f"{type(error).__name__}: {error}"
                )
                research_history_errors[timeframe] = error_text
                fallback = (
                    research_15m if timeframe == "15m"
                    else research_1h if timeframe == "1h"
                    else []
                )
                research_acquisition[timeframe] = (
                    _market_structure_acquisition_record(
                        timeframe=timeframe,
                        requested_start_ms=range_start,
                        requested_end_ms=end_time_ms,
                        candles=fallback,
                        status=(
                            "ERROR_WITH_LEGACY_FALLBACK"
                            if timeframe in {"15m", "1h"} else "ERROR"
                        ),
                        source=(
                            f"LEGACY_PRODUCTION_{timeframe.upper()}_FALLBACK"
                            if timeframe in {"15m", "1h"} else "NO_FALLBACK"
                        ),
                        error=error_text,
                    )
                )
    coverage_by_timeframe = {
        "15m": max((int(candle[6]) + 1 for candle in candles_15m), default=start_time_ms),
        "1h": max((int(candle[6]) + 1 for candle in candles_1h), default=start_time_ms),
    }
    fully_covered = all(
        coverage_by_timeframe[timeframe] >= end_time_ms - (end_time_ms % interval_ms)
        for timeframe, interval_ms in (("15m", 15 * 60_000), ("1h", 60 * 60_000))
    )
    return {
        "historyScope": MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
        "warmupStartTimeMs": start_time_ms,
        "historyEndTimeMs": end_time_ms,
        "historyCoverageThroughMs": end_time_ms if fully_covered else min(coverage_by_timeframe.values()),
        "historyCoverageByTimeframeMs": coverage_by_timeframe,
        "15m": candles_15m,
        "1h": candles_1h,
        "research15m": research_15m,
        "research1h": research_1h,
        "4h": candles_4h,
        "listingStartMs": listing_start_ms,
        "researchAcquisitionStartMsByTimeframe": research_acquisition_starts,
        "researchAcquisitionByTimeframe": research_acquisition,
        "researchHistoryErrorsByTimeframe": research_history_errors,
    }


def market_structure_batch_history_bounds(batch_context, post_entry_config=POST_ENTRY_CONFIG):
    """Return fixed warm-up bounds including the complete post-entry horizon."""
    if not batch_context.effective_times_utc:
        raise ValueError("MarketStructure batch history için effective time eksik.")
    start_ms = int(batch_context.effective_times_utc[0].timestamp() * 1000)
    last_ms = int(batch_context.effective_times_utc[-1].timestamp() * 1000)
    return (
        start_ms - MARKET_STRUCTURE_BACKTEST_WARMUP_DAYS * 86_400_000,
        last_ms + post_entry_config.horizon_minutes * 60_000,
    )


def _closed_contiguous_history_view(candles, interval_ms, analysis_time_ms):
    """Select one causal prefix and validate exactly the legacy grid rules."""
    if not isinstance(candles, list):
        return [], False
    try:
        eligible = [candle for candle in candles if int(candle[6]) < analysis_time_ms]
        if not eligible:
            return eligible, False
        opens = [int(candle[0]) for candle in eligible]
        closes = [int(candle[6]) for candle in eligible]
    except (IndexError, TypeError, ValueError):
        return [], False
    if any(
        open_time % interval_ms != 0 or close_time != open_time + interval_ms - 1
        for open_time, close_time in zip(opens, closes)
    ) or any(current - previous != interval_ms for previous, current in zip(opens, opens[1:])):
        return eligible, False
    required_through = analysis_time_ms - (analysis_time_ms % interval_ms)
    return eligible, closes[-1] + 1 >= required_through


class _PreparedObservationHistory:
    """Views over the run's immutable history, scoped to one observation call."""

    def __init__(self, history, analysis_time_ms):
        self.history = history
        self.cutoff = int(analysis_time_ms)
        self.closed = {}
        self.contiguous = False
        self.covers = False
        if not isinstance(history, dict):
            return
        valid = []
        for timeframe, interval in (("15m", 15 * 60_000), ("1h", 60 * 60_000)):
            selected, complete = _closed_contiguous_history_view(history.get(timeframe), interval, self.cutoff)
            self.closed[timeframe] = selected
            valid.append(complete)
            if not complete:
                # Match the legacy all() short circuit, including malformed
                # later timeframes that must not be inspected on fallback.
                return
        self.contiguous = all(valid)
        coverage = history.get("historyCoverageByTimeframeMs")
        self.covers = self.contiguous and isinstance(coverage, dict) and all(
            not isinstance(coverage.get(timeframe), bool)
            and isinstance(coverage.get(timeframe), int)
            and coverage[timeframe] >= self.cutoff - (self.cutoff % interval)
            for timeframe, interval in (("15m", 15 * 60_000), ("1h", 60 * 60_000))
        )

    def research(self, key, default):
        # Deliberately lazy: malformed research input must fail at the same
        # point as before, after the base observation was acquired.
        if key not in self.history:
            return list(default)
        return [candle for candle in self.history[key] if int(candle[6]) < self.cutoff]


def _market_structure_history_contiguous_through(history, analysis_time_ms):
    if not isinstance(history, dict):
        return False
    analysis_time_ms = int(analysis_time_ms)

    return all(
        _closed_contiguous_history_view(history.get(timeframe), interval_ms, analysis_time_ms)[1]
        for timeframe, interval_ms in (("15m", 15 * 60_000), ("1h", 60 * 60_000))
    )


def market_structure_history_covers(history, analysis_time_ms):
    if not _market_structure_history_contiguous_through(history, analysis_time_ms):
        return False
    coverage = history.get("historyCoverageByTimeframeMs")
    if not isinstance(coverage, dict):
        return False
    analysis_time_ms = int(analysis_time_ms)
    return all(
        not isinstance(coverage.get(timeframe), bool)
        and isinstance(coverage.get(timeframe), int)
        and coverage[timeframe] >= analysis_time_ms - (analysis_time_ms % interval_ms)
        for timeframe, interval_ms in (("15m", 15 * 60_000), ("1h", 60 * 60_000))
    )


def _market_structure_shadow_contract(
    status, *, snapshot=None, error=None, quality_reasons=None, research=None,
    role_policy=None,
):
    result = {
        "marketStructure": copy.deepcopy(snapshot),
        "marketStructureStatus": status,
        "marketStructureQualityReasons": list(quality_reasons or []),
        "marketStructureError": error,
        "marketStructureIntegrationVersion": MARKET_STRUCTURE_INTEGRATION_VERSION,
    }
    if research is not None:
        result["marketStructureResearch"] = copy.deepcopy(research)
    if role_policy is not None:
        result["marketStructureRolePolicy"] = copy.deepcopy(role_policy)
    return result


def build_role_policy_observation(shared_kernel_result=None, *, error=None):
    """Build a fail-open, LONG-scoped OBSERVE contract from the shared kernel."""
    kernel = shared_kernel_result if isinstance(shared_kernel_result, dict) else {}
    selector = kernel.get("selector") if isinstance(kernel.get("selector"), dict) else {}
    selected = (
        selector.get("selectedSupport")
        if isinstance(selector.get("selectedSupport"), dict) else None
    )
    stage = selected.get("roleLifecycleStage") if selected else None
    contestation = selected.get("contestationState") if selected else "NORMAL"
    # A timestamp-collector or kernel failure may leave enough fallback data to
    # describe the selected level, but it must not create an intervention
    # hypothesis.  Keep the observed selector telemetry and fail open to an
    # explicit OBSERVE_ONLY policy decision.
    policy = evaluate_role_policy(
        role_lifecycle_stage=None if error else stage,
        contestation_state="NORMAL" if error else contestation,
    )
    selector_outcome = (
        "RESEARCH_DATA_ERROR" if error else
        "NO_APPLICABLE_SUPPORT" if selected is None else "SELECTED"
    )
    policy.update({
        "decisionImpact": "OBSERVE_ONLY",
        "productionActionAllowed": False,
        "rawSignalStatus": None,
        "effectiveSignalStatus": None,
        "hypotheticalPolicyStatusCap": (
            "WATCH" if policy["desiredDecision"] == "FORCE_WATCH"
            else "REJECT" if policy["desiredDecision"] == "REJECT"
            else None
        ),
        "selectedSupportId": None if selected is None else selected.get("zoneId"),
        "selectedSupport": copy.deepcopy(selected),
        "observedRoleLifecycleStage": stage,
        "observedContestationState": contestation,
        "selectorOutcome": selector_outcome,
        "selectorTelemetry": copy.deepcopy(selector),
        "roleLifecycleKernelVersion": kernel.get("kernelVersion"),
        "roleLifecycleKernelSemanticManifestHash": kernel.get(
            "semanticManifestHash"
        ),
        "rolePolicySemanticManifestHash": ROLE_POLICY_OBSERVE_MANIFEST_HASH,
        "researchDataError": error is not None,
        "error": error,
    })
    return policy


def finalize_role_policy_status(candidate):
    """Bind raw/effective status without mutating the raw classifier output."""
    policy = candidate.get("marketStructureRolePolicy")
    if not isinstance(policy, dict):
        return candidate
    # This is the immutable per-evaluation classifier output.  The canonical
    # base lifecycle may later retain an earlier status for a PARTIAL update;
    # that lifecycle status is a different concept and must not overwrite the
    # role-policy path or LONG policy input.
    raw_status = candidate.get("rawSignalStatus", candidate.get("signalStatus"))
    policy["rawSignalStatus"] = raw_status
    # Release B/C is OBSERVE-only.  Effective status is therefore the raw
    # classifier status even when the desired counterfactual cap is WATCH.
    policy["policyStatusCap"] = None
    policy["effectiveSignalStatus"] = raw_status
    candidate["rawSignalStatus"] = raw_status
    candidate["effectiveSignalStatus"] = raw_status
    return candidate


def build_market_structure_shadow_from_history(
    candles_15m, candles_1h, cutoff_time_ms, reference_price, *,
    history_scope=MARKET_STRUCTURE_ROLLING_HISTORY_SCOPE,
    research_candles_15m=None, macro_candles_1h=None, candles_4h=None,
    listing_start_ms=None,
    research_acquisition_start_ms_by_timeframe=None,
    research_acquisition_by_timeframe=None,
    research_history_errors_by_timeframe=None,
    research_config=MARKET_STRUCTURE_RESEARCH_CONFIG,
):
    """Analyze closed history with rolling-live or fixed-warm-up semantics."""
    try:
        required_15m = MARKET_STRUCTURE_CONFIG.timeframe_15m.required_history_bars
        required_1h = MARKET_STRUCTURE_CONFIG.timeframe_1h.required_history_bars
        full_candles_15m = list(candles_15m)
        full_candles_1h = list(candles_1h)
        candles_15m = list(full_candles_15m)
        candles_1h = list(full_candles_1h)
        if history_scope == MARKET_STRUCTURE_ROLLING_HISTORY_SCOPE:
            candles_15m = candles_15m[-required_15m:]
            candles_1h = candles_1h[-required_1h:]
        elif history_scope != MARKET_STRUCTURE_FULL_HISTORY_SCOPE:
            raise ValueError("MarketStructure history scope geçersiz.")
        if any(int(candle[6]) >= int(cutoff_time_ms) for candle in candles_15m + candles_1h):
            raise ValueError("MarketStructure history analysis time sonrasındaki candle içeremez.")
        # The OBSERVE policy and Research exporter share this same causal
        # timestamp/kernel input.  Collection is decision-neutral and therefore
        # always enabled; failures remain fail-open telemetry.
        timestamp_collection_requested = True
        native_snapshot = MARKET_STRUCTURE_ENGINE.analyze(
            candles_15m=candles_15m,
            candles_1h=candles_1h,
            analysis_time_ms=int(cutoff_time_ms),
            reference_price=float(reference_price),
        ).to_dict()
        research_input_errors = dict(
            research_history_errors_by_timeframe or {}
        )
        research_preparation_errors = {}
        try:
            research_history_15m = list(
                full_candles_15m
                if research_candles_15m is None else research_candles_15m
            )
        except Exception as research_input_error:
            research_history_15m = list(full_candles_15m)
            research_input_errors["15m"] = (
                f"{type(research_input_error).__name__}: "
                f"{research_input_error}"
            )
            research_preparation_errors["15m"] = research_input_errors["15m"]
        try:
            research_candles_1h = list(
                full_candles_1h
                if macro_candles_1h is None else macro_candles_1h
            )
        except Exception as research_input_error:
            research_candles_1h = list(full_candles_1h)
            research_input_errors["1h"] = (
                f"{type(research_input_error).__name__}: "
                f"{research_input_error}"
            )
            research_preparation_errors["1h"] = research_input_errors["1h"]
        try:
            research_candles_4h = list(candles_4h or [])
        except Exception as research_input_error:
            research_candles_4h = []
            research_input_errors["4h"] = (
                f"{type(research_input_error).__name__}: "
                f"{research_input_error}"
            )
            research_preparation_errors["4h"] = research_input_errors["4h"]

        research_kernel_snapshot = native_snapshot
        historical_level_registry_context = {
            "registryVersion": HISTORICAL_LEVEL_REGISTRY_VERSION,
            "status": "DISABLED",
            "decisionImpact": "SHADOW_ONLY",
            "productionConsumersAllowed": False,
        }
        if research_config.historical_level_registry_enabled:
            registry_floor_ms = (
                int(cutoff_time_ms)
                - research_config.historical_level_registry_1h_lookback_days
                * 86_400_000
            )
            try:
                registry_candles_1h = [
                    item for item in research_candles_1h
                    if int(
                        item.open_time_ms
                        if hasattr(item, "open_time_ms") else item[0]
                    )
                    >= registry_floor_ms
                ]
                historical_registry = HISTORICAL_LEVEL_REGISTRY_CACHE.get_or_build(
                    registry_candles_1h,
                    analysis_time_ms=int(cutoff_time_ms),
                    config=MARKET_STRUCTURE_CONFIG,
                )
                research_kernel_snapshot, registry_merge = (
                    merge_recent_snapshot_with_historical_registry(
                        native_snapshot, historical_registry
                    )
                )
                historical_level_registry_context = {
                    key: copy.deepcopy(value)
                    for key, value in historical_registry.items()
                    if key != "snapshot"
                }
                registry_history_start = historical_registry.get(
                    "historyStartMs"
                )
                registry_listing_floor = (
                    None
                    if listing_start_ms is None
                    else int(listing_start_ms)
                    - int(listing_start_ms) % (60 * 60_000)
                )
                registry_full_policy_coverage = bool(
                    isinstance(registry_history_start, int)
                    and registry_history_start
                    <= registry_floor_ms + 60 * 60_000
                )
                registry_listing_bounded_coverage = bool(
                    isinstance(registry_history_start, int)
                    and registry_listing_floor is not None
                    and registry_listing_floor >= registry_floor_ms
                    and registry_history_start <= registry_listing_floor
                )
                historical_level_registry_context.update({
                    "requestedStartMs": registry_floor_ms,
                    "coverageClassification": (
                        "FULL_POLICY_LOOKBACK"
                        if registry_full_policy_coverage else (
                            "EXHAUSTIVE_FROM_LISTING"
                            if registry_listing_bounded_coverage
                            else "PARTIAL_LOOKBACK"
                        )
                    ),
                    "requestedRangeComplete": registry_full_policy_coverage,
                    "historyExhaustiveFromListing": (
                        registry_listing_bounded_coverage
                    ),
                    "absenceInterpretable": bool(
                        registry_full_policy_coverage
                        or registry_listing_bounded_coverage
                    ),
                })
                historical_level_registry_context["merge"] = registry_merge
            except Exception as registry_error:
                historical_level_registry_context = {
                    "registryVersion": HISTORICAL_LEVEL_REGISTRY_VERSION,
                    "status": "ERROR_NATIVE_FALLBACK",
                    "error": (
                        f"{type(registry_error).__name__}: {registry_error}"
                    ),
                    "decisionImpact": "SHADOW_ONLY",
                    "productionConsumersAllowed": False,
                }
        zone_timestamps_by_id = None
        timestamp_collection_error = None
        if timestamp_collection_requested:
            try:
                zone_timestamps_by_id = build_explicit_zone_timestamp_sidecar(
                    research_kernel_snapshot
                )
            except Exception as timestamp_error:
                timestamp_collection_error = (
                    f"{type(timestamp_error).__name__}: {timestamp_error}"
                )
                zone_timestamps_by_id = {
                    "__collector__": {
                        "status": "ERROR_SHADOW_ONLY",
                        "error": timestamp_collection_error,
                    },
                }
        shared_role_kernel = None
        role_kernel_error = None
        try:
            shared_role_kernel = RoleLifecycleKernel.evaluate_snapshot(
                research_kernel_snapshot,
                analysis_time_ms=int(cutoff_time_ms),
                entry_price=float(reference_price),
                max_distance_pct=3.0,
                zone_timestamps_by_id=zone_timestamps_by_id,
            )
        except Exception as kernel_error:
            role_kernel_error = (
                f"{type(kernel_error).__name__}: {kernel_error}"
            )
        # The registry kernel is a research-only counterfactual.  Preserve the
        # existing OBSERVE role-policy surface by evaluating it from the
        # unmodified native snapshot and its own explicit timestamp sidecar.
        policy_role_kernel = None
        policy_kernel_error = None
        try:
            policy_zone_timestamps = build_explicit_zone_timestamp_sidecar(
                native_snapshot
            )
            policy_role_kernel = RoleLifecycleKernel.evaluate_snapshot(
                native_snapshot,
                analysis_time_ms=int(cutoff_time_ms),
                entry_price=float(reference_price),
                max_distance_pct=3.0,
                zone_timestamps_by_id=policy_zone_timestamps,
            )
        except Exception as kernel_error:
            policy_kernel_error = (
                f"{type(kernel_error).__name__}: {kernel_error}"
            )
        role_policy_observation = build_role_policy_observation(
            policy_role_kernel,
            error=policy_kernel_error,
        )
        snapshot = build_market_structure_projection(
            native_snapshot,
            history_bars_15m=len(candles_15m),
            history_bars_1h=len(candles_1h),
            history_scope=history_scope,
        )
        coverage_by_timeframe = {
            "15m": max((int(candle[6]) + 1 for candle in candles_15m), default=0),
            "1h": max((int(candle[6]) + 1 for candle in candles_1h), default=0),
        }
        history_current = all(
            coverage_by_timeframe[timeframe]
            >= int(cutoff_time_ms) - (int(cutoff_time_ms) % interval_ms)
            for timeframe, interval_ms in (("15m", 15 * 60_000), ("1h", 60 * 60_000))
        )
        snapshot["integrationProjection"]["historyCoverageByTimeframeMs"] = coverage_by_timeframe
        snapshot["integrationProjection"]["historyCoverageThroughMs"] = (
            int(cutoff_time_ms) if history_current else min(coverage_by_timeframe.values())
        )
        diagnostics = snapshot.get("diagnostics", {}).get("timeframes", {})
        quality_reasons = []
        for timeframe in ("15m", "1h"):
            tf_diagnostics = diagnostics.get(timeframe, {})
            if not tf_diagnostics.get("historyRequirementMet", False):
                quality_reasons.append(f"INSUFFICIENT_{timeframe.upper()}_HISTORY")
        if history_scope == MARKET_STRUCTURE_FULL_HISTORY_SCOPE and not history_current:
            quality_reasons.append("MARKET_STRUCTURE_HISTORY_STALE")
        status = (
            MARKET_STRUCTURE_STATUS_PARTIAL
            if quality_reasons else MARKET_STRUCTURE_STATUS_AVAILABLE
        )
        contract = _market_structure_shadow_contract(
            status, snapshot=snapshot, quality_reasons=quality_reasons,
            role_policy=role_policy_observation,
        )
        # Research is failure-isolated: no exception here may change the
        # already-computed production-compatible MarketStructure envelope.
        try:
            research = build_market_structure_research_context(
                recent_shadow=contract,
                native_recent_snapshot=research_kernel_snapshot,
                candles_15m=research_history_15m,
                candles_1h=candles_1h,
                macro_candles_1h=research_candles_1h,
                candles_4h=research_candles_4h,
                analysis_time_ms=int(cutoff_time_ms),
                entry_price=float(reference_price),
                listing_start_ms=(
                    int(listing_start_ms) if listing_start_ms is not None else None
                ),
                acquisition_start_ms_by_timeframe=(
                    research_acquisition_start_ms_by_timeframe
                ),
                acquisition_by_timeframe=research_acquisition_by_timeframe,
                acquisition_errors_by_timeframe=(
                    research_input_errors
                ),
                zone_timestamps_by_id=zone_timestamps_by_id,
                shared_role_lifecycle_kernel_result=shared_role_kernel,
                historical_level_registry_context=(
                    historical_level_registry_context
                ),
                config=research_config,
            )
            if research is not None:
                if research_preparation_errors:
                    research["status"] = "ERROR"
                    research["inputPreparationErrorsByTimeframe"] = (
                        copy.deepcopy(research_preparation_errors)
                    )
                contract["marketStructureResearch"] = research
        except Exception as research_error:
            if research_config.any_enabled:
                contract["marketStructureResearch"] = {
                    "marketStructureResearchVersion": MARKET_STRUCTURE_RESEARCH_VERSION,
                    "status": "ERROR",
                    "decisionImpact": "SHADOW_ONLY",
                    "productionConsumersAllowed": False,
                    "error": f"{type(research_error).__name__}: {research_error}",
                }
        return contract
    except QuotaEmergencyError:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        return _market_structure_shadow_contract(
            MARKET_STRUCTURE_STATUS_UNAVAILABLE,
            error=f"{type(error).__name__}: {error}",
            quality_reasons=["MARKET_STRUCTURE_ANALYSIS_FAILED"],
            role_policy=build_role_policy_observation(
                error=f"{type(error).__name__}: {error}"
            ),
        )


def build_market_structure_shadow(
    symbol, cutoff_time_ms, reference_price, historical=False, *,
    listing_start_ms=None, research_config=MARKET_STRUCTURE_RESEARCH_CONFIG,
):
    """Build additive market-structure data without affecting scanner decisions."""
    try:
        candles_15m = get_futures_klines(
            symbol, "15m", MARKET_STRUCTURE_FETCH_LIMIT, cutoff_time_ms, historical
        )
        candles_1h = get_futures_klines(
            symbol, "1h", MARKET_STRUCTURE_FETCH_LIMIT, cutoff_time_ms, historical
        )
        research_15m = list(candles_15m)
        research_1h = list(candles_1h)
        candles_4h = []
        acquisition_starts = None
        acquisition_by_timeframe = None
        acquisition_errors = {}
        if research_config.extended_history_enabled:
            coverage_history_requested = bool(
                research_config.historical_structure_context_enabled
                or research_config.macro_structure_memory_enabled
            )
            policy_start = max(
                0,
                int(cutoff_time_ms)
                - research_config.extended_1h_lookback_days * 86_400_000,
            )
            resolved_listing = (
                None if listing_start_ms is None else int(listing_start_ms)
            )
            research_15m_policy_start = max(
                0,
                int(cutoff_time_ms)
                - research_config.recent_structure_lookback_days * 86_400_000,
            )
            research_15m_start = _market_structure_research_acquisition_start(
                research_15m_policy_start,
                resolved_listing,
                15 * 60_000,
            )
            research_1h_start = _market_structure_research_acquisition_start(
                policy_start, resolved_listing, 60 * 60_000,
            )
            research_4h_start = (
                _market_structure_research_acquisition_start(
                    0, resolved_listing, 4 * 60 * 60_000,
                )
            )
            acquisition_ranges = []
            if coverage_history_requested:
                acquisition_ranges.append(("15m", research_15m_start))
            acquisition_ranges.append(("1h", research_1h_start))
            if coverage_history_requested:
                acquisition_ranges.append(("4h", research_4h_start))
            acquisition_starts = dict(acquisition_ranges)
            acquisition_by_timeframe = {}
            for timeframe, range_start in acquisition_ranges:
                try:
                    loaded = (
                        MARKET_STRUCTURE_HISTORICAL_CANDLE_CACHE
                        .get_or_load_incremental(
                            symbol, timeframe, range_start,
                            int(cutoff_time_ms),
                            lambda gap_start, gap_end, timeframe=timeframe: (
                                get_market_structure_candle_range(
                                    symbol, timeframe, gap_start, gap_end,
                                )
                            ),
                        )
                    )
                    if timeframe == "15m":
                        research_15m = loaded
                    elif timeframe == "1h":
                        research_1h = loaded
                    else:
                        candles_4h = loaded
                    acquisition_by_timeframe[timeframe] = (
                        _market_structure_acquisition_record(
                            timeframe=timeframe,
                            requested_start_ms=range_start,
                            requested_end_ms=int(cutoff_time_ms),
                            candles=loaded,
                            status="AVAILABLE",
                            source="EXTENDED_RANGE_CACHE",
                        )
                    )
                except QuotaEmergencyError:
                    raise
                except Exception as error:
                    error_text = (
                        f"{type(error).__name__}: {error}"
                    )
                    acquisition_errors[timeframe] = error_text
                    fallback = (
                        research_15m if timeframe == "15m"
                        else research_1h if timeframe == "1h"
                        else []
                    )
                    acquisition_by_timeframe[timeframe] = (
                        _market_structure_acquisition_record(
                            timeframe=timeframe,
                            requested_start_ms=range_start,
                            requested_end_ms=int(cutoff_time_ms),
                            candles=fallback,
                            status=(
                                "ERROR_WITH_LEGACY_FALLBACK"
                                if timeframe in {"15m", "1h"} else "ERROR"
                            ),
                            source=(
                                f"LEGACY_PRODUCTION_{timeframe.upper()}_FALLBACK"
                                if timeframe in {"15m", "1h"}
                                else "NO_FALLBACK"
                            ),
                            error=error_text,
                        )
                    )
        return build_market_structure_shadow_from_history(
            candles_15m, candles_1h, cutoff_time_ms, reference_price,
            research_candles_15m=research_15m,
            macro_candles_1h=research_1h,
            candles_4h=candles_4h,
            listing_start_ms=listing_start_ms,
            research_acquisition_start_ms_by_timeframe=acquisition_starts,
            research_acquisition_by_timeframe=acquisition_by_timeframe,
            research_history_errors_by_timeframe=acquisition_errors,
            research_config=research_config,
        )
    except QuotaEmergencyError:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        error_text = f"{type(error).__name__}: {error}"
        return _market_structure_shadow_contract(
            MARKET_STRUCTURE_STATUS_UNAVAILABLE,
            error=error_text,
            quality_reasons=["MARKET_STRUCTURE_ANALYSIS_FAILED"],
            # An acquisition failure is still a causal scanner evaluation.
            # Persist an explicit fail-open policy event so an existing
            # FORCE_WATCH path cannot be misclassified as a natural non-release.
            role_policy=build_role_policy_observation(error=error_text),
        )


def get_outcome_klines(symbol, start_time_ms, end_time_ms, limit):
    return get_json(FUTURES_BASE_URL, "/fapi/v1/klines", {
        "symbol": symbol,
        "interval": "15m",
        "startTime": start_time_ms,
        "endTime": end_time_ms,
        "limit": limit,
    })


def get_outcome_klines_paginated(symbol, start_time_ms, end_time_ms):
    candles, cursor = [], start_time_ms
    while cursor <= end_time_ms:
        page = get_outcome_klines(symbol, cursor, end_time_ms, 1000)
        if not page:
            break
        candles.extend(page)
        next_cursor = int(page[-1][6]) + 1
        if next_cursor <= cursor:
            raise RuntimeError("Outcome kline pagination ilerlemedi.")
        cursor = next_cursor
        if len(page) < 1000:
            break
    return candles


def get_micro_reversal_5m_klines(symbol, start_time_ms, end_time_ms, as_of_time_ms):
    """Fetch only closed Binance Futures 5m candles for the micro research pass."""
    end_time_ms = min(int(end_time_ms), int(as_of_time_ms))
    start_time_ms = int(start_time_ms)
    if end_time_ms <= start_time_ms:
        return []
    expected = max(1, (end_time_ms - start_time_ms) // (5 * 60_000) + 1)
    data = get_json(FUTURES_BASE_URL, "/fapi/v1/klines", {
        "symbol": symbol,
        "interval": "5m",
        "startTime": start_time_ms,
        "endTime": end_time_ms - 1,
        "limit": min(1000, expected),
    })
    return [
        candle for candle in data
        if int(candle[0]) >= start_time_ms and int(candle[6]) < as_of_time_ms
    ]


def get_v1_micro_1m_klines(symbol, start_time_ms, end_time_ms, as_of_time_ms):
    """Fetch an exact closed 1m range with an open-exclusive upper bound."""
    start_time_ms = int(start_time_ms)
    requested_end_ms = int(end_time_ms)
    as_of_time_ms = int(as_of_time_ms)
    if requested_end_ms <= start_time_ms:
        return []
    # Provider contract is exact/open-exclusive. A not-yet-closed scheduled bar
    # remains a null micro row rather than being rounded or forward-filled.
    data = get_json(FUTURES_BASE_URL, "/fapi/v1/klines", {
        "symbol": symbol,
        "interval": "1m",
        "startTime": start_time_ms,
        "endTime": requested_end_ms - 1,
        "limit": min(1000, max(1, (requested_end_ms - start_time_ms) // 60_000)),
    })
    return [
        candle for candle in data
        if start_time_ms <= int(candle[0]) < requested_end_ms
        and (int(candle[0]) + 60_000) <= as_of_time_ms
    ]


def get_spot_klines(symbol, cutoff_time_ms, historical=False):
    params = {
        "symbol": symbol, "interval": "15m", "limit": 30,
    }
    if historical:
        params["endTime"] = cutoff_time_ms
    data = get_json(SPOT_BASE_URL, "/api/v3/klines", params)
    return [candle for candle in data if int(candle[6]) < cutoff_time_ms]


def get_spot_klines_range(symbol, start_time_ms, end_time_ms):
    """Fetch an exhaustively paged UTC 15m spot range for Stage-4 prefetch."""
    cursor = int(start_time_ms)
    end_time_ms = int(end_time_ms)
    records = []
    complete = False
    while cursor <= end_time_ms:
        page = get_json(SPOT_BASE_URL, "/api/v3/klines", {
            "symbol": symbol, "interval": "15m", "startTime": cursor,
            "endTime": end_time_ms, "limit": 1000,
        })
        if not isinstance(page, list):
            raise RuntimeError("Spot prefetch response list olmalıdır.")
        if not page:
            complete = True
            break
        records.extend(page)
        next_cursor = int(page[-1][0]) + 15 * 60_000
        if next_cursor <= cursor:
            raise RuntimeError("Spot prefetch pagination ilerlemedi.")
        cursor = next_cursor
        if len(page) < 1000 or cursor > end_time_ms:
            complete = True
            break
    return {"records": records, "complete": complete}


def build_historical_ticker(symbol, cutoff_time_ms):
    hourly_klines = get_futures_klines(
        symbol, "1h", HISTORICAL_HOURLY_FETCH_LIMIT, cutoff_time_ms, historical=True
    )
    if len(hourly_klines) < MINIMUM_HOURLY_CANDLES:
        return None, hourly_klines
    recent_24 = hourly_klines[-HISTORICAL_VOLUME_WINDOW_HOURS:]
    first_open = float(recent_24[0][1])
    last_close = float(recent_24[-1][4])
    if first_open == 0:
        return None, hourly_klines
    return {
        "symbol": symbol,
        "lastPrice": str(last_close),
        "quoteVolume": str(sum(float(candle[7]) for candle in recent_24)),
        "priceChangePercent": str((last_close - first_open) / first_open * 100),
    }, hourly_klines


def get_historical_funding_rate(symbol, cutoff_time_ms):
    data = get_json(FUTURES_BASE_URL, "/fapi/v1/fundingRate", {
        "symbol": symbol, "startTime": cutoff_time_ms - 7 * 86_400_000,
        "endTime": cutoff_time_ms, "limit": 1000,
    })
    records = [item for item in data if int(item["fundingTime"]) <= cutoff_time_ms]
    if not records:
        return None
    return float(max(records, key=lambda item: int(item["fundingTime"]))["fundingRate"]) * 100


def get_funding_rate_history_range(symbol, start_time_ms, end_time_ms):
    """Fetch an exhaustively paged inclusive funding range for Stage-4 prefetch."""
    cursor = int(start_time_ms)
    end_time_ms = int(end_time_ms)
    records = []
    complete = False
    while cursor <= end_time_ms:
        page = get_json(FUTURES_BASE_URL, "/fapi/v1/fundingRate", {
            "symbol": symbol, "startTime": cursor,
            "endTime": end_time_ms, "limit": 1000,
        })
        if not isinstance(page, list):
            raise RuntimeError("Funding prefetch response list olmalıdır.")
        if not page:
            complete = True
            break
        records.extend(page)
        next_cursor = int(page[-1]["fundingTime"]) + 1
        if next_cursor <= cursor:
            raise RuntimeError("Funding prefetch pagination ilerlemedi.")
        cursor = next_cursor
        if len(page) < 1000 or cursor > end_time_ms:
            complete = True
            break
    return {"records": records, "complete": complete}


def get_open_interest_history(symbol, end_time):
    return get_json(FUTURES_BASE_URL, "/futures/data/openInterestHist", {
        "symbol": symbol, "period": "15m", "limit": LIVE_OPERATION_OI_SAMPLE_COUNT,
        "endTime": end_time,
    })


def calculate_ema(closes, period):
    if len(closes) < period:
        return []
    ema_values = [sum(closes[:period]) / period]
    multiplier = 2 / (period + 1)
    for close in closes[period:]:
        ema_values.append(close * multiplier + ema_values[-1] * (1 - multiplier))
    return ema_values


def calculate_hourly_metrics(closed_1h):
    if len(closed_1h) < MINIMUM_HOURLY_CANDLES:
        return None
    highs = [float(candle[2]) for candle in closed_1h]
    lows = [float(candle[3]) for candle in closed_1h]
    closes = [float(candle[4]) for candle in closed_1h]
    true_ranges = [max(highs[index] - lows[index], abs(highs[index] - closes[index - 1]),
                       abs(lows[index] - closes[index - 1])) for index in range(1, len(closes))]
    atr_14 = sum(true_ranges[-14:]) / 14
    latest_close = closes[-1]
    ema20_values = calculate_ema(closes, 20)
    ema50_values = calculate_ema(closes, 50)
    if latest_close <= 0 or atr_14 <= 0 or len(ema20_values) < 2 or not ema50_values:
        return None
    ema20 = ema20_values[-1]
    previous_ema20 = ema20_values[-2]
    ema50 = ema50_values[-1]
    atr_pct = atr_14 / latest_close * 100
    return {
        "atrPct1h": atr_pct,
        "smaAtrPct1h": atr_pct,
        "ema20_1h": ema20,
        "ema50_1h": ema50,
        "atr14_1h": atr_14,
        "smaAtr14_1h": atr_14,
        "trend1h": "BULLISH" if latest_close > ema20 and ema20 > previous_ema20 and ema20 > ema50
        else "IMPROVING" if latest_close > ema20 and ema20 > previous_ema20 else "NEUTRAL_OR_BEARISH",
        "trendScore": (3 if latest_close > ema20 and ema20 > previous_ema20 else 0)
        + (2 if ema20 > ema50 else 0),
    }


def _format_breakout_level(level):
    return format(float(level), ".16g")


def _build_breakout_attempt_id(open_time, level):
    return f"{int(open_time)}-{_format_breakout_level(level)}"


def build_breakout_observation_window(closed_15m):
    """Return the compact local candle window used by lifecycle tracking."""
    observations = {}
    for candle in closed_15m[-BREAKOUT_OBSERVATION_WINDOW_CANDLES:]:
        observation = {
            "openTime": int(candle[0]),
            "closeTime": int(candle[6]),
            "low": float(candle[3]),
            "close": float(candle[4]),
        }
        observations[observation["closeTime"]] = observation
    return [observations[close_time] for close_time in sorted(observations)]


def detect_breakout_attempts(closed_15m):
    """Return deterministic breakout attempts visible in the recent analysis window.

    A breakout attempt starts when a candle closes above the highest high of the
    preceding resistance lookback. It remains HOLDING until a later candle closes
    at or below that level. A successful retest touches the level intrabar and
    closes back above it before failure.
    """
    if len(closed_15m) < BREAKOUT_RESISTANCE_LOOKBACK_CANDLES + 1:
        return []
    recent_start = max(
        BREAKOUT_RESISTANCE_LOOKBACK_CANDLES,
        len(closed_15m) - BREAKOUT_EVENT_SEARCH_CANDLES,
    )
    attempts = []
    for absolute_index in range(recent_start, len(closed_15m)):
        previous = closed_15m[
            absolute_index - BREAKOUT_RESISTANCE_LOOKBACK_CANDLES:absolute_index
        ]
        if len(previous) < BREAKOUT_RESISTANCE_LOOKBACK_CANDLES:
            continue
        resistance = max(float(candle[2]) for candle in previous)
        breakout_candle = closed_15m[absolute_index]
        if float(breakout_candle[4]) <= resistance:
            continue
        failure_index = next(
            (
                index for index in range(absolute_index + 1, len(closed_15m))
                if float(closed_15m[index][4]) <= resistance
            ),
            None,
        )
        failure_candle = (
            closed_15m[failure_index] if failure_index is not None else None
        )
        evaluation_end = failure_index if failure_index is not None else len(closed_15m)
        retest_times = [
            int(candle[6])
            for candle in closed_15m[absolute_index + 1:evaluation_end]
            if float(candle[3]) <= resistance < float(candle[4])
        ]
        attempts.append({
            "attemptId": _build_breakout_attempt_id(breakout_candle[0], resistance),
            "level": resistance,
            "breakoutCandleOpenTime": int(breakout_candle[0]),
            "breakoutCandleCloseTime": int(breakout_candle[6]),
            "status": (
                BREAKOUT_ATTEMPT_FAILED
                if failure_candle is not None
                else BREAKOUT_ATTEMPT_HOLDING
            ),
            "barsSinceBreakout": len(closed_15m) - 1 - absolute_index,
            "firstFailureTime": int(failure_candle[6]) if failure_candle is not None else None,
            "retestCount": len(retest_times),
            "retestCandleCloseTimes": retest_times,
        })
    return attempts


def build_breakout_snapshot_fields(attempts):
    attempts = copy.deepcopy(attempts or [])
    initial = copy.deepcopy(attempts[0]) if attempts else {}
    latest = copy.deepcopy(attempts[-1]) if attempts else {}
    return {
        "breakoutAttempts": attempts,
        "initialVisibleBreakoutAttempt": initial,
        "latestBreakoutAttempt": latest,
        "initialBreakoutLevel": initial.get("level"),
        "latestBreakoutLevel": latest.get("level"),
        "initialSetupHolding": initial.get("status") == BREAKOUT_ATTEMPT_HOLDING,
        "latestBreakoutAttemptHolding": latest.get("status") == BREAKOUT_ATTEMPT_HOLDING,
        "breakoutAttemptCount": len(attempts),
        "retestCount": int(latest.get("retestCount", 0)) if latest else 0,
    }


def calculate_breakout(closed_15m, breakout_attempts=None):
    attempts = (
        detect_breakout_attempts(closed_15m)
        if breakout_attempts is None
        else breakout_attempts
    )
    current_resistance = max(
        float(candle[2])
        for candle in closed_15m[-(BREAKOUT_RESISTANCE_LOOKBACK_CANDLES + 1):-1]
    )
    latest_close = float(closed_15m[-1][4])
    if not attempts:
        return current_resistance, False, None, "NO_BREAKOUT", 0
    latest_attempt = attempts[-1]
    breakout_level = float(latest_attempt["level"])
    breakout_open_time = int(latest_attempt["breakoutCandleOpenTime"])
    breakout_index = next(
        index for index, candle in enumerate(closed_15m)
        if int(candle[0]) == breakout_open_time
    )
    if latest_close <= breakout_level:
        return breakout_level, False, None, "FAILED_BREAKOUT", 0
    if any(
        float(candle[4]) <= breakout_level
        for candle in closed_15m[breakout_index + 1:]
    ):
        return current_resistance, False, None, "NO_BREAKOUT", 0
    bars_since = len(closed_15m) - 1 - breakout_index
    if bars_since == 0:
        return breakout_level, True, bars_since, "FRESH_BREAKOUT", 15
    if bars_since == 1:
        return breakout_level, True, bars_since, "RECENT_BREAKOUT", 12
    if bars_since == 2:
        return breakout_level, True, bars_since, "LATE_BREAKOUT", 8
    if bars_since == 3:
        return breakout_level, True, bars_since, "LATE_BREAKOUT", 4
    return breakout_level, True, bars_since, "STALE_BREAKOUT", 0


def spot_confirmation_from_candles(candles, target_open_time):
    """Evaluate the existing spot RVOL contract from an already selected window."""
    if len(candles) < SPOT_RVOL_LOOKBACK_CANDLES + 1:
        return None, "UNAVAILABLE", 0
    target_index = next((index for index, candle in enumerate(candles)
                         if int(candle[0]) == int(target_open_time)), None)
    if target_index is None or target_index < SPOT_RVOL_LOOKBACK_CANDLES:
        return None, "TIME_MISMATCH", 0
    target_candle = candles[target_index]
    average_volume = sum(
        float(candle[7])
        for candle in candles[target_index - SPOT_RVOL_LOOKBACK_CANDLES:target_index]
    ) / SPOT_RVOL_LOOKBACK_CANDLES
    if average_volume <= 0:
        return None, "UNAVAILABLE", 0
    rvol = float(target_candle[7]) / average_volume
    if rvol >= 2.5:
        return rvol, "STRONG", 5
    if rvol >= 1.5:
        return rvol, "MODERATE", 3
    if rvol >= 1.0:
        return rvol, "WEAK", 1
    return rvol, "ABSENT", 0


def spot_confirmation(symbol, spot_symbols, cutoff_time_ms, target_open_time, historical=False):
    if symbol not in spot_symbols:
        return None, "NO_SPOT_PAIR", 0
    try:
        candles = get_spot_klines(symbol, cutoff_time_ms, historical)
        return spot_confirmation_from_candles(candles, target_open_time)
    except QuotaEmergencyError:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError):
        return None, "UNAVAILABLE", 0


def funding_details(funding_rate):
    if funding_rate is None:
        return 0, "FUNDING_UNAVAILABLE", None
    if funding_rate > EXTREME_POSITIVE_FUNDING_THRESHOLD_PCT:
        return -10, "LONG_CROWDING", "Funding aşırı pozitif; long tarafı kalabalık olabilir"
    if funding_rate > MILD_POSITIVE_FUNDING_THRESHOLD_PCT:
        return -3, "MILD_LONG_CROWDING", "Funding pozitif ve yükselmiş"
    if funding_rate < NEGATIVE_FUNDING_THRESHOLD_PCT:
        return 0, "SHORT_CROWDING", None
    return 0, "FUNDING_NEUTRAL", None


def positioning_details(oi_change, funding_rate, taker_buy_share, breakout_holding, close_location):
    if (oi_change >= NEW_POSITION_OI_THRESHOLD_PCT and funding_rate is not None
            and funding_rate < NEGATIVE_FUNDING_THRESHOLD_PCT and taker_buy_share >= 52):
        return "SHORT_SQUEEZE_SETUP", 20, 0, "Negatif funding, artan OI ve güçlü taker alımı", None
    if (oi_change >= NEW_POSITION_OI_THRESHOLD_PCT and funding_rate is not None
            and funding_rate < NEGATIVE_FUNDING_THRESHOLD_PCT and taker_buy_share <= 48
            and breakout_holding and close_location is not None and close_location >= 0.70):
        return "SHORT_PRESSURE_ABSORBED", 17, 0, "Negatif funding ve artan OI'ye rağmen fiyat kırılım üzerinde tutuluyor", None
    if (oi_change >= NEW_POSITION_OI_THRESHOLD_PCT and taker_buy_share >= 52
            and funding_rate is not None and funding_rate <= MILD_POSITIVE_FUNDING_THRESHOLD_PCT):
        return "FRESH_LONG_MOMENTUM", 18, 0, "Artan OI ve güçlü taker alımı; funding aşırı değil", None
    if oi_change >= NEW_POSITION_OI_THRESHOLD_PCT and taker_buy_share >= 52 and funding_rate is None:
        return "MOMENTUM_FUNDING_UNAVAILABLE", 10, 0, None, "Funding verisi olmadığı için pozisyonlanma teyidi eksik"
    if (oi_change <= SHORT_COVERING_OI_THRESHOLD_PCT and funding_rate is not None
            and funding_rate < NEGATIVE_FUNDING_THRESHOLD_PCT):
        return "SHORT_COVERING_IN_PROGRESS", 6, 0, None, "Short kapanışları hareketi ilerletiyor olabilir; yeni pozisyon girişi zayıf"
    if oi_change <= 0 and taker_buy_share <= 48:
        return "WEAK_PARTICIPATION", 0, -5, None, "Fiyat yükselirken OI ve agresif alım desteği zayıf"
    return "MIXED_POSITIONING", 0, 0, None, None


def score_parts(volume, normalized_move, futures_rvol):
    liquidity = 10 if volume >= 100_000_000 else 7 if volume >= 25_000_000 else 4
    normalized = 20 if normalized_move < 2.5 else 12 if normalized_move < 3.5 else 5
    if normalized_move < 1.5:
        normalized = 10
    futures = 8 if futures_rvol < 2.5 else 12 if futures_rvol < 3 else 16 if futures_rvol < 5 else 20
    return liquidity, normalized, futures


def _legacy_phase1_rejection(reason, prefilter_passed, hourly_analyzed, *, pre_oi_eligible=False):
    return {
        "status": "REJECTED",
        "result": {
            "rejected": reason,
            "prefilterPassed": bool(prefilter_passed),
            "hourlyAnalyzed": bool(hourly_analyzed),
        },
        "preOiEligible": bool(pre_oi_eligible),
    }


def _build_phase1_15m_feature_context(closed_15m):
    return build_15m_base_feature_context(
        closed_15m,
        price_change_window_candles=PRICE_CHANGE_WINDOW_CANDLES,
    )


def _evaluate_legacy_price_gate(context):
    if (context["close4CandlesAgo"] == 0 or context["latestVolume"] == 0
            or context["totalVolume1h"] == 0):
        return _legacy_phase1_rejection(
            "insufficient15mData", False, False, pre_oi_eligible=False
        )
    price_change = context["priceChange"]
    if price_change < MIN_PRICE_CHANGE_1H_PCT:
        return _legacy_phase1_rejection(
            "priceChangeTooLow", False, False, pre_oi_eligible=False
        )
    if price_change > MAX_PRICE_CHANGE_1H_PCT:
        return _legacy_phase1_rejection(
            "priceChangeTooHigh", False, False, pre_oi_eligible=False
        )
    return None


def _extend_phase1_breakout_rvol_features(context):
    closed_15m = context["closed15m"]
    breakout_attempts = detect_breakout_attempts(closed_15m)
    breakout_observation_window = build_breakout_observation_window(closed_15m)
    breakout_snapshot = build_breakout_snapshot_fields(breakout_attempts)
    breakout_level, breakout_holding, bars_since, freshness, breakout_score = calculate_breakout(
        closed_15m, breakout_attempts
    )
    breakout_features = build_breakout_rvol_feature_context(
        closed_15m,
        breakout_level=breakout_level,
        breakout_holding=breakout_holding,
        bars_since_breakout=bars_since,
        breakout_freshness=freshness,
        breakout_attempts=breakout_attempts,
        breakout_observation_window=breakout_observation_window,
        breakout_snapshot=breakout_snapshot,
        rvol_lookback_candles=BREAKOUT_RESISTANCE_LOOKBACK_CANDLES,
    )
    context.update({
        "breakoutLevel": breakout_level,
        "breakoutHolding": breakout_holding,
        "barsSince": bars_since,
        "freshness": freshness,
        "breakoutScore": breakout_score,
        "futuresRvol": breakout_features["relativeVolume15m"],
        "breakoutCandleRvol": breakout_features["breakoutCandleRvol15m"],
        "breakoutCandleOpenTime": breakout_features["breakoutCandleOpenTime"],
        "breakoutSnapshot": breakout_snapshot,
        "breakoutObservationWindow": breakout_observation_window,
        "breakoutFeatures": breakout_features,
    })
    return context


def _evaluate_legacy_rvol_gate(context):
    futures_rvol = context.get("futuresRvol")
    if futures_rvol is None:
        return _legacy_phase1_rejection(
            "insufficient15mData", False, False, pre_oi_eligible=False
        )
    if futures_rvol < MIN_RELATIVE_VOLUME_15M:
        return _legacy_phase1_rejection(
            "rvolTooLow", False, False, pre_oi_eligible=False
        )
    return None


def _extend_phase1_hourly_features(context, hourly):
    hourly_features = build_hourly_feature_context(
        latest_close=context["latestClose"],
        close_4_candles_ago=context["close4CandlesAgo"],
        hourly=hourly,
    )
    context.update({
        "hourly": hourly,
        "normalizedMove": hourly_features["normalizedMove1h"],
        "hourlyFeatures": hourly_features,
    })
    return context


def _evaluate_legacy_hourly_gate(context):
    if context["hourly"]["atrPct1h"] < MIN_ATR_PCT_1H:
        return _legacy_phase1_rejection(
            "atrPct1hTooLow", True, True, pre_oi_eligible=True
        )
    if context["normalizedMove"] < MIN_NORMALIZED_MOVE_ATR:
        return _legacy_phase1_rejection(
            "normalizedMoveTooLow", True, True, pre_oi_eligible=True
        )
    return None


def analyze_symbol_phase_1(ticker, cutoff_time_ms, historical=False, hourly_klines=None):
    symbol = ticker["symbol"]
    pre_oi_eligible = False
    operation_rvol = None
    try:
        closed_15m = get_futures_klines(symbol, "15m", 30, cutoff_time_ms, historical)
        if len(closed_15m) < MINIMUM_CLOSED_15M_CANDLES:
            return _legacy_phase1_rejection(
                "insufficient15mData", False, False, pre_oi_eligible=False
            )

        operation_rvol = live_operation_current_rvol(closed_15m)
        context = _build_phase1_15m_feature_context(closed_15m)
        price_rejection = _evaluate_legacy_price_gate(context)
        if price_rejection is not None:
            if not historical:
                price_rejection["result"]["_liveOperationRvol15m"] = operation_rvol
            return price_rejection

        _extend_phase1_breakout_rvol_features(context)
        rvol_rejection = _evaluate_legacy_rvol_gate(context)
        if rvol_rejection is not None:
            if not historical:
                rvol_rejection["result"]["_liveOperationRvol15m"] = operation_rvol
            return rvol_rejection

        pre_oi_eligible = True
        closed_1h = hourly_klines if hourly_klines is not None else get_futures_klines(
            symbol, "1h", HISTORICAL_HOURLY_FETCH_LIMIT, cutoff_time_ms, historical
        )
        hourly = calculate_hourly_metrics(closed_1h)
        if hourly is None:
            rejection = _legacy_phase1_rejection(
                "hourlyDataInsufficient", True, True, pre_oi_eligible=True
            )
            if not historical:
                rejection["result"]["_liveOperationRvol15m"] = operation_rvol
            return rejection
        _extend_phase1_hourly_features(context, hourly)
        hourly_rejection = _evaluate_legacy_hourly_gate(context)
        if hourly_rejection is not None:
            if not historical:
                hourly_rejection["result"]["_liveOperationRvol15m"] = operation_rvol
            return hourly_rejection

        # Preserve the pre-Stage-2 phase-1 context contract used by runtime/tests.
        return {"status": "CONTINUE", "preOiEligible": True,
                "_liveOperationRvol15m": operation_rvol, "context": {
            "closed15m": context["closed15m"], "latest": context["latest"],
            "latestClose": context["latestClose"],
            "close4CandlesAgo": context["close4CandlesAgo"],
            "totalVolume1h": context["totalVolume1h"],
            "takerBuyVolume1h": context["takerBuyVolume1h"],
            "latestVolume": context["latestVolume"], "priceChange": context["priceChange"],
            "breakoutLevel": context["breakoutLevel"],
            "breakoutHolding": context["breakoutHolding"],
            "barsSince": context["barsSince"], "freshness": context["freshness"],
            "breakoutScore": context["breakoutScore"], "futuresRvol": context["futuresRvol"],
            "breakoutCandleRvol": context["breakoutCandleRvol"],
            "breakoutCandleOpenTime": context["breakoutCandleOpenTime"],
            "breakoutSnapshot": context["breakoutSnapshot"],
            "breakoutObservationWindow": context["breakoutObservationWindow"],
            "hourly": context["hourly"], "normalizedMove": context["normalizedMove"],
            # Additive internal-only current-time calculations for the shared core.
            "baseFeatureContext": {
                key: copy.deepcopy(context.get(key))
                for key in (
                    "takerBuyShare15mPct", "takerBuyShare1hPct", "cvdProxy1hQuote",
                    "cvdDeltaRatio1hPct", "cvdDirection", "takerDeltaDirection",
                )
            },
            "breakoutFeatures": copy.deepcopy(context["breakoutFeatures"]),
            "hourlyFeatures": copy.deepcopy(context["hourlyFeatures"]),
        }}
    except QuotaEmergencyError:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        uncertain = {"status": "UNCERTAIN", "result": {
            "error": f"{symbol}: {error}", "symbol": symbol,
        }, "preOiEligible": pre_oi_eligible}
        if not historical:
            uncertain["result"]["_liveOperationRvol15m"] = operation_rvol
        return uncertain


def _evaluate_legacy_oi_context(oi_context, symbol):
    if oi_context["sampleCount"] < OI_SAMPLE_COUNT:
        return {"uncertain": "oiWindowMisaligned", "symbol": symbol,
                "prefilterPassed": True, "hourlyAnalyzed": False}
    window = oi_context["openInterestWindowMinutes"]
    if window is None or not OI_WINDOW_MINIMUM_MINUTES <= window <= OI_WINDOW_MAXIMUM_MINUTES:
        return {"uncertain": "oiWindowMisaligned", "symbol": symbol,
                "prefilterPassed": True, "hourlyAnalyzed": False}
    if oi_context["openInterestOldest"] == 0:
        return {"uncertain": "oiUnavailable", "symbol": symbol,
                "prefilterPassed": True, "hourlyAnalyzed": False}
    return None


def _phase_context_base_features(phase_context):
    base = phase_context.get("baseFeatureContext")
    if base:
        return base
    # Backward-compatible support for Stage-1 callers/tests that provide the
    # pre-Stage-2 phase-1 context contract without additive internal fields.
    return build_15m_base_feature_context(
        phase_context["closed15m"],
        price_change_window_candles=PRICE_CHANGE_WINDOW_CANDLES,
    )


def _phase_context_breakout_features(phase_context):
    breakout_features = phase_context.get("breakoutFeatures")
    if breakout_features:
        return breakout_features
    snapshot = copy.deepcopy(phase_context.get("breakoutSnapshot") or {})
    return {
        "breakout": bool(phase_context.get("breakoutHolding")),
        "breakoutLevel": phase_context.get("breakoutLevel"),
        "breakoutHolding": bool(phase_context.get("breakoutHolding")),
        "barsSinceBreakout": phase_context.get("barsSince"),
        "breakoutFreshness": phase_context.get("freshness"),
        "breakoutObservationWindow": copy.deepcopy(
            phase_context.get("breakoutObservationWindow") or []
        ),
        "breakoutAttempts": copy.deepcopy(snapshot.get("breakoutAttempts") or []),
        "initialVisibleBreakoutAttempt": copy.deepcopy(
            snapshot.get("initialVisibleBreakoutAttempt") or {}
        ),
        "latestBreakoutAttempt": copy.deepcopy(snapshot.get("latestBreakoutAttempt") or {}),
        "initialBreakoutLevel": snapshot.get("initialBreakoutLevel"),
        "latestBreakoutLevel": snapshot.get("latestBreakoutLevel"),
        "initialSetupHolding": snapshot.get("initialSetupHolding"),
        "latestBreakoutAttemptHolding": snapshot.get("latestBreakoutAttemptHolding"),
        "breakoutAttemptCount": snapshot.get("breakoutAttemptCount"),
        "retestCount": snapshot.get("retestCount"),
    }


def _build_scanner_feature_core(
    *, ticker, cutoff_time_ms, historical, phase_context, oi_context,
    funding_rate, funding_data_available, spot_symbol, spot_rvol, spot_status,
    spot_data_quality, spot_universe_available, positioning, positioning_score,
    funding_modifier, risk_modifier, breakout_extension_atr, candle_shape_context,
    excess_volatility_risk, buyer_absorption_risk, leverage_only_move,
):
    latest_close = phase_context["latestClose"]
    current_price = latest_close if historical else float(ticker["lastPrice"])
    base = _phase_context_base_features(phase_context)
    breakout_features = _phase_context_breakout_features(phase_context)
    hourly_features = phase_context.get("hourlyFeatures") or build_hourly_feature_context(
        latest_close=latest_close,
        close_4_candles_ago=phase_context["close4CandlesAgo"],
        hourly=phase_context["hourly"],
    )

    funding_available = bool(funding_data_available and funding_rate is not None)
    spot_pair_available = (
        None if not spot_universe_available else spot_status != "NO_SPOT_PAIR"
    )
    spot_observation_available = spot_rvol is not None
    spot_data_available = spot_observation_available
    spot_unavailable_reason = (
        None if spot_observation_available else
        "SPOT_CATALOG_UNAVAILABLE" if not spot_universe_available else spot_status
    )
    time_alignment_available = spot_status != "TIME_MISMATCH"
    data_quality = "COMPLETE"
    if (not funding_data_available or funding_rate is None or not spot_universe_available
            or spot_status in {"UNAVAILABLE", "TIME_MISMATCH"}):
        data_quality = "PARTIAL"
    missing_features = []
    if not funding_available:
        missing_features.append("fundingRatePct")
    if not spot_universe_available or spot_status in {"UNAVAILABLE", "TIME_MISMATCH"}:
        missing_features.append("spotRvol15m")
    if spot_status == "TIME_MISMATCH":
        missing_features.append("spotTimeAlignment")

    breakout_group = {
        key: copy.deepcopy(breakout_features.get(key))
        for key in (
            "breakout", "breakoutLevel", "breakoutHolding", "barsSinceBreakout",
            "breakoutFreshness", "breakoutObservationWindow", "breakoutAttempts",
            "initialVisibleBreakoutAttempt", "latestBreakoutAttempt",
            "initialBreakoutLevel", "latestBreakoutLevel", "initialSetupHolding",
            "latestBreakoutAttemptHolding", "breakoutAttemptCount", "retestCount",
        )
    }
    breakout_group["breakoutExtensionAtr"] = breakout_extension_atr

    core = build_feature_snapshot_core(
        identity={
            "symbol": ticker["symbol"],
            "analysisTimeMs": int(cutoff_time_ms),
            "analysisPrice": latest_close,
            "currentPrice": current_price,
            "signalCandleOpenTime": int(phase_context["latest"][0]),
            "signalCandleCloseTime": int(phase_context["latest"][6]),
        },
        price={
            "quoteVolume24h": float(ticker["quoteVolume"]),
            "priceChange24hPct": float(ticker["priceChangePercent"]),
            "priceChange1hPct": phase_context["priceChange"],
        },
        hourly=hourly_features,
        volume_order_flow={
            "relativeVolume15m": phase_context["futuresRvol"],
            "rvolBasis": "LATEST_CANDLE",
            "rvolCandleOpenTime": int(phase_context["latest"][0]),
            "breakoutCandleRvol15m": phase_context["breakoutCandleRvol"],
            "breakoutCandleOpenTime": phase_context["breakoutCandleOpenTime"],
            "takerBuyShare15mPct": base.get("takerBuyShare15mPct"),
            "takerBuyShare1hPct": base.get("takerBuyShare1hPct"),
            "cvdProxy1hQuote": base.get("cvdProxy1hQuote"),
            "cvdDeltaRatio1hPct": base.get("cvdDeltaRatio1hPct"),
            "cvdDirection": base.get("cvdDirection"),
            "takerDeltaDirection": base.get("takerDeltaDirection"),
        },
        oi={
            key: oi_context.get(key)
            for key in (
                "openInterestChange1hPct", "openInterestOldest", "openInterestLatest",
                "openInterestValueOldest", "openInterestValueLatest",
                "openInterestLatestTimestamp", "openInterestCutoffTime",
                "openInterestWindowMinutes", "oiDataAvailable", "oiChangeAvailable",
                "oiSampleCount", "oiNow", "oi15mAgo", "oi30mAgo",
                "oiReturn15m", "absOiReturn15m", "oiDirection",
                "oiAcceleration15",
            )
        },
        funding={
            "fundingRatePct": funding_rate,
            "fundingDataAvailable": funding_available,
        },
        spot={
            "spotSymbol": spot_symbol,
            "spotRvol15m": spot_rvol,
            "spotConfirmation": spot_status,
            "spotDataQuality": spot_data_quality,
            "spotDataAvailable": spot_data_available,
            "spotPairAvailable": spot_pair_available,
            "spotObservationAvailable": spot_observation_available,
            "spotUnavailableReason": spot_unavailable_reason,
            "spotContextState": "SPOT_UNKNOWN",
            "spotRvol15mNow": spot_rvol,
            "futuresRvol15mNow": phase_context.get("futuresRvol"),
            "timeAlignmentAvailable": time_alignment_available,
        },
        breakout=breakout_group,
        candle_shape=candle_shape_context,
        positioning={
            "positioningScenario": positioning,
            "positioningScore": positioning_score,
            "fundingModifier": funding_modifier,
            "riskModifier": risk_modifier,
            "excessVolatilityRisk": excess_volatility_risk,
            "buyerAbsorptionRisk": buyer_absorption_risk,
            "leverageOnlyMove": leverage_only_move,
        },
        quality={
            "dataQuality": data_quality,
            "missingFeatures": missing_features,
        },
    )
    return feature_snapshot_json_contract(core)


def _build_legacy_candidate_result(
    feature_core, *, scanned_at, historical, breakout_score, hourly_trend_score,
    spot_score, funding_label, funding_warning, positioning_reason,
    positioning_warning,
):
    symbol = feature_core["symbol"]
    price_change = feature_core["priceChange1hPct"]
    normalized_move = feature_core["normalizedMove1h"]
    futures_rvol = feature_core["relativeVolume15m"]
    breakout_holding = feature_core["breakoutHolding"]
    freshness = feature_core["breakoutFreshness"]
    funding_rate = feature_core["fundingRatePct"]
    taker_share_15m = feature_core["takerBuyShare15mPct"]
    oi_change = feature_core["openInterestChange1hPct"]
    lower_wick_ratio = feature_core["lowerWickRatio"]
    close_location = feature_core["closeLocation"]
    positioning = feature_core["positioningScenario"]
    positioning_score = feature_core["positioningScore"]
    funding_modifier = feature_core["fundingModifier"]
    risk_modifier = feature_core["riskModifier"]

    liquidity, normalized_score, futures_score = score_parts(
        feature_core["quoteVolume24h"], normalized_move, futures_rvol
    )
    raw_score = (liquidity + normalized_score + futures_score + breakout_score + hourly_trend_score
                 + spot_score + positioning_score + funding_modifier + risk_modifier)
    score = max(0, min(100, raw_score))

    labels = [freshness, funding_label, positioning]
    if feature_core["dataQuality"] == "PARTIAL":
        labels.append("DATA_INCOMPLETE")
    reasons = [
        f"1 saatlik hareket normal volatilitenin {normalized_move:.2f} katı",
        f"Futures 15 dakikalık hacmi ortalamanın {futures_rvol:.2f} katı",
    ]
    warnings = []
    if freshness == "FRESH_BREAKOUT":
        reasons.append("Son tamamlanan mum direnç üzerinde kapandı")
    elif breakout_holding:
        reasons.append("Fiyat daha önce kırılan direnç seviyesinin üzerinde kalıyor")
    if feature_core["trend1h"] == "BULLISH":
        labels.append("BULLISH_1H_TREND")
        reasons.append("1 saatlik trend EMA20 ve EMA50 ile uyumlu")
    elif feature_core["trend1h"] == "IMPROVING":
        labels.append("IMPROVING_1H_TREND")
    if feature_core["spotConfirmation"] in ("STRONG", "MODERATE"):
        labels.append("SPOT_CONFIRMED")
        reasons.append("Spot hacmi hareketi doğruluyor")
    if positioning_reason:
        reasons.append(positioning_reason)
    if funding_warning:
        warnings.append(funding_warning)
    if positioning_warning:
        warnings.append(positioning_warning)
    if freshness == "FAILED_BREAKOUT":
        warnings.append("Kırılım korunamadı")
    if freshness == "STALE_BREAKOUT":
        warnings.append("Kırılım eski; giriş geç kalmış olabilir")
    if feature_core["excessVolatilityRisk"]:
        labels.append("OVEREXTENDED_MOVE")
        warnings.append("ATR'ye göre hareket aşırı uzamış olabilir")
    if feature_core["emaDistanceAtr"] > 2:
        labels.append("OVEREXTENDED_FROM_MEAN")
        warnings.append("1 saatlik EMA20'den 2 ATR'den fazla uzak")
    breakout_extension_atr = feature_core["breakoutExtensionAtr"]
    if breakout_extension_atr is not None:
        if breakout_extension_atr <= 0.25:
            labels.append("NEAR_BREAKOUT_LEVEL")
        elif breakout_extension_atr <= 0.75:
            labels.append("MODERATE_EXTENSION")
        elif breakout_extension_atr <= 1.25:
            labels.append("EXTENDED_FROM_BREAKOUT")
        else:
            labels.append("OVEREXTENDED_FROM_BREAKOUT")
            warnings.append("Fiyat kırılım seviyesinden 1,25 ATR'den fazla uzak")
    if feature_core["leverageOnlyMove"]:
        labels.append("LEVERAGE_ONLY_MOVE")
        warnings.append("Futures hacmi güçlü fakat spot hacim doğrulaması zayıf")
    if feature_core["buyerAbsorptionRisk"]:
        labels.append("BUYER_ABSORPTION_RISK")
        warnings.append("Agresif alımlar fiyatı yukarı taşıyamıyor olabilir")
    if (lower_wick_ratio is not None and taker_share_15m <= 45 and close_location >= .70
            and lower_wick_ratio >= .20 and oi_change >= 5):
        labels.append("SELLER_ABSORPTION_POSSIBLE")
        warnings.append("Agresif satışlar fiyat tarafından emiliyor olabilir")

    confirmation_blockers = {
        "OVEREXTENDED_MOVE", "OVEREXTENDED_FROM_BREAKOUT", "BUYER_ABSORPTION_RISK",
        "OVEREXTENDED_FROM_MEAN", "LONG_CROWDING", "FAILED_BREAKOUT", "DATA_INCOMPLETE",
    }
    confirmed = (not confirmation_blockers.intersection(labels)
                 and score >= 70
                 and price_change >= CONFIRMED_MIN_PRICE_CHANGE_1H_PCT
                 and normalized_move >= CONFIRMED_MIN_NORMALIZED_MOVE_ATR
                 and futures_rvol >= CONFIRMED_MIN_RELATIVE_VOLUME_15M
                 and positioning in {"FRESH_LONG_MOMENTUM", "SHORT_SQUEEZE_SETUP", "SHORT_PRESSURE_ABSORBED"}
                 and (freshness in {"FRESH_BREAKOUT", "RECENT_BREAKOUT"}
                      or feature_core["spotConfirmation"] == "STRONG"))
    signal_status = "CONFIRMED" if confirmed else "WATCH"
    if freshness == "FRESH_BREAKOUT" and breakout_holding:
        setup_type = "BREAKOUT_NOW"
    elif freshness in {"RECENT_BREAKOUT", "LATE_BREAKOUT"} and breakout_holding:
        setup_type = "BREAKOUT_HOLD"
    elif freshness == "FAILED_BREAKOUT":
        setup_type = "FAILED_BREAKOUT"
    elif freshness == "STALE_BREAKOUT":
        setup_type = "STALE_BREAKOUT"
    else:
        setup_type = "MOMENTUM_BELOW_RESISTANCE"
    labels.insert(0, signal_status)

    outcome_contract = create_outcome_contract(feature_core["signalCandleCloseTime"])
    result = {
        "symbol": symbol, "signalStatus": signal_status, "score": score,
        "analysisTimeMs": feature_core["analysisTimeMs"],
        "candidateEligibilityVersion": CANDIDATE_ELIGIBILITY_VERSION,
        "legacyScore": score,
        "lastPrice": feature_core["analysisPrice"] if historical else feature_core["currentPrice"],
        "quoteVolume24h": feature_core["quoteVolume24h"],
        "priceChange24hPct": feature_core["priceChange24hPct"],
        "priceChange1hPct": feature_core["priceChange1hPct"],
        "atrPct1h": feature_core["atrPct1h"], "smaAtrPct1h": feature_core["smaAtrPct1h"],
        "atr14_1h": feature_core["atr14_1h"], "smaAtr14_1h": feature_core["smaAtr14_1h"],
        "normalizedMove1h": feature_core["normalizedMove1h"],
        "ema20_1h": feature_core["ema20_1h"], "ema50_1h": feature_core["ema50_1h"],
        "emaDistanceAtr": feature_core["emaDistanceAtr"], "trend1h": feature_core["trend1h"],
        "relativeVolume15m": feature_core["relativeVolume15m"], "rvolBasis": feature_core["rvolBasis"],
        "rvolCandleOpenTime": feature_core["rvolCandleOpenTime"],
        "breakoutCandleRvol15m": feature_core["breakoutCandleRvol15m"],
        "breakoutCandleOpenTime": feature_core["breakoutCandleOpenTime"],
        "takerBuyShare15mPct": feature_core["takerBuyShare15mPct"],
        "takerBuyShare1hPct": feature_core["takerBuyShare1hPct"],
        "cvdProxy1hQuote": feature_core["cvdProxy1hQuote"],
        "cvdDeltaRatio1hPct": feature_core["cvdDeltaRatio1hPct"],
        "cvdDirection": feature_core["cvdDirection"],
        "takerDeltaDirection": feature_core["takerDeltaDirection"],
        "openInterestChange1hPct": feature_core["openInterestChange1hPct"],
        "openInterestOldest": feature_core["openInterestOldest"],
        "openInterestLatest": feature_core["openInterestLatest"],
        "openInterestValueOldest": feature_core["openInterestValueOldest"],
        "openInterestValueLatest": feature_core["openInterestValueLatest"],
        "openInterestLatestTimestamp": feature_core["openInterestLatestTimestamp"],
        "openInterestCutoffTime": feature_core["openInterestCutoffTime"],
        "openInterestWindowMinutes": feature_core["openInterestWindowMinutes"],
        "oiNow": feature_core["oiNow"],
        "oi15mAgo": feature_core["oi15mAgo"],
        "oi30mAgo": feature_core["oi30mAgo"],
        "oiReturn15m": feature_core["oiReturn15m"],
        "absOiReturn15m": feature_core["absOiReturn15m"],
        "oiDirection": feature_core["oiDirection"],
        "oiAcceleration15": feature_core["oiAcceleration15"],
        "fundingRatePct": funding_rate,
        "excessVolatilityRisk": feature_core["excessVolatilityRisk"],
        "buyerAbsorptionRisk": feature_core["buyerAbsorptionRisk"],
        "leverageOnlyMove": feature_core["leverageOnlyMove"],
        "breakout": feature_core["breakout"],
        "breakoutLevel": feature_core["breakoutLevel"],
        "breakoutHolding": feature_core["breakoutHolding"],
        "barsSinceBreakout": feature_core["barsSinceBreakout"],
        "breakoutFreshness": feature_core["breakoutFreshness"],
        "breakoutObservationWindow": copy.deepcopy(feature_core["breakoutObservationWindow"]),
        "breakoutAttempts": copy.deepcopy(feature_core["breakoutAttempts"]),
        "initialVisibleBreakoutAttempt": copy.deepcopy(feature_core["initialVisibleBreakoutAttempt"]),
        "latestBreakoutAttempt": copy.deepcopy(feature_core["latestBreakoutAttempt"]),
        "initialBreakoutLevel": feature_core["initialBreakoutLevel"],
        "latestBreakoutLevel": feature_core["latestBreakoutLevel"],
        "initialSetupHolding": feature_core["initialSetupHolding"],
        "latestBreakoutAttemptHolding": feature_core["latestBreakoutAttemptHolding"],
        "breakoutAttemptCount": feature_core["breakoutAttemptCount"],
        "retestCount": feature_core["retestCount"],
        "breakoutExtensionAtr": feature_core["breakoutExtensionAtr"],
        "setupType": setup_type,
        "spotSymbol": feature_core["spotSymbol"], "spotRvol15m": feature_core["spotRvol15m"],
        "spotConfirmation": feature_core["spotConfirmation"],
        "spotDataQuality": feature_core["spotDataQuality"],
        "oiDataAvailable": feature_core["oiDataAvailable"],
        "fundingDataAvailable": feature_core["fundingDataAvailable"],
        "spotDataAvailable": feature_core["spotDataAvailable"],
        "spotPairAvailable": feature_core["spotPairAvailable"],
        "spotObservationAvailable": feature_core["spotObservationAvailable"],
        "spotUnavailableReason": feature_core["spotUnavailableReason"],
        "spotContextState": feature_core["spotContextState"],
        "spotRvol15mNow": feature_core["spotRvol15mNow"],
        "spotRvol15m15mAgo": feature_core["spotRvol15m15mAgo"],
        "futuresRvol15mNow": feature_core["futuresRvol15mNow"],
        "futuresRvol15m15mAgo": feature_core["futuresRvol15m15mAgo"],
        "spotFuturesRvolSpread": feature_core["spotFuturesRvolSpread"],
        "spotFuturesRvolSpreadDelta15": feature_core["spotFuturesRvolSpreadDelta15"],
        "timeAlignmentAvailable": feature_core["timeAlignmentAvailable"],
        "positioningScenario": positioning, "positioningScore": positioning_score,
        "signalPrice": feature_core["analysisPrice"], "analysisPrice": feature_core["analysisPrice"],
        "currentPrice": feature_core["currentPrice"], "dataQuality": feature_core["dataQuality"],
        "dataSourceMode": "POINT_IN_TIME" if historical else "LIVE",
        "historicalUniversePolicy": "CURRENT_CATALOG_FILTERED_BY_LISTING_DATES" if historical else None,
        "signalCandleOpenTime": feature_core["signalCandleOpenTime"],
        "signalCandleCloseTime": feature_core["signalCandleCloseTime"],
        **outcome_contract,
        "distanceFromSignalPct": 0 if historical else (
            (feature_core["currentPrice"] - feature_core["analysisPrice"])
            / feature_core["analysisPrice"] * 100
        ),
        "scoreBreakdown": {
            "liquidity": liquidity, "normalizedMomentum": normalized_score,
            "futuresRvol": futures_score, "breakoutFreshness": breakout_score,
            "trend1h": hourly_trend_score, "spotConfirmation": spot_score,
            "positioning": positioning_score, "fundingModifier": funding_modifier,
            "riskModifier": risk_modifier, "rawScore": raw_score, "maxPossibleScore": 95,
        },
        "labels": list(dict.fromkeys(labels)), "reasons": reasons, "warnings": warnings,
        "scannedAt": scanned_at,
    }
    return result


def analyze_symbol(ticker, funding, cutoff_time_ms, scanned_at, spot_symbols,
                   funding_data_available=True, spot_universe_available=True,
                   historical=False, hourly_klines=None, phase_1=None):
    symbol = ticker["symbol"]
    listing_start_ms = ticker.get("_marketStructureListingStartMs")
    phase_1 = phase_1 or analyze_symbol_phase_1(
        ticker, cutoff_time_ms, historical, hourly_klines
    )
    if phase_1["status"] != "CONTINUE":
        return phase_1["result"]
    try:
        phase_context = phase_1["context"]
        market_structure_history = phase_1.get("_marketStructureHistory")
        latest = phase_context["latest"]
        latest_close = phase_context["latestClose"]
        hourly = phase_context["hourly"]
        analysis_cutoff_time = int(latest[6]) + 1

        raw_oi_history = get_open_interest_history(symbol, analysis_cutoff_time)
        ordered_oi_history = sorted(
            (
                item for item in raw_oi_history
                if int(item["timestamp"]) <= analysis_cutoff_time
            ),
            key=lambda item: int(item["timestamp"]),
        )
        scanner_oi_history = ordered_oi_history[-OI_SAMPLE_COUNT:]
        oi_context = build_oi_feature_context(scanner_oi_history, analysis_cutoff_time)
        oi_rejection = _evaluate_legacy_oi_context(oi_context, symbol)
        if oi_rejection is not None:
            if not historical:
                oi_rejection["_liveOperationRvol15m"] = phase_1.get(
                    "_liveOperationRvol15m"
                )
            return oi_rejection

        oi_change = oi_context["openInterestChange1hPct"]
        funding_rate = funding if isinstance(funding, float) else (
            float(funding["lastFundingRate"]) * 100 if funding is not None else None
        )
        ema_distance_atr = phase_context.get("hourlyFeatures", {}).get("emaDistanceAtr")
        if ema_distance_atr is None:
            ema_distance_atr = (latest_close - hourly["ema20_1h"]) / hourly["atr14_1h"]
        breakout_extension_atr = None
        if phase_context["breakoutHolding"]:
            breakout_extension_atr = (
                latest_close - phase_context["breakoutLevel"]
            ) / hourly["atr14_1h"]

        rvol_target_open_time = int(latest[0])
        spot_symbol = SPOT_SYMBOL_ALIASES.get(symbol, symbol)
        if spot_universe_available:
            spot_rvol, spot_status, spot_score = spot_confirmation(
                spot_symbol, spot_symbols, cutoff_time_ms, rvol_target_open_time, historical
            )
        else:
            spot_rvol, spot_status, spot_score = None, "UNAVAILABLE", 0

        candle_shape_context = build_candle_shape_feature_context(latest)
        base = _phase_context_base_features(phase_context)
        taker_share_15m = base.get("takerBuyShare15mPct")
        taker_share_1h = base.get("takerBuyShare1hPct")
        close_location = candle_shape_context["closeLocation"]
        positioning, positioning_score, risk_modifier, positioning_reason, positioning_warning = positioning_details(
            oi_change, funding_rate, taker_share_1h,
            phase_context["breakoutHolding"], close_location,
        )
        funding_modifier, funding_label, funding_warning = funding_details(funding_rate)

        spot_data_quality = "AVAILABLE"
        if spot_status == "NO_SPOT_PAIR":
            spot_data_quality = "NOT_APPLICABLE"
        elif spot_status in {"UNAVAILABLE", "TIME_MISMATCH"}:
            spot_data_quality = "UNAVAILABLE"

        normalized_move = phase_context["normalizedMove"]
        excess_volatility_risk = normalized_move >= EXCESS_VOLATILITY_NORMALIZED_MOVE_ATR
        leverage_only_move = (
            phase_context["futuresRvol"] >= LEVERAGE_ONLY_MIN_FUTURES_RVOL
            and spot_rvol is not None
            and spot_rvol < LEVERAGE_ONLY_MAXIMUM_SPOT_RVOL
        )
        buyer_absorption_risk = (
            candle_shape_context["upperWickRatio"] is not None
            and taker_share_15m >= BUYER_ABSORPTION_MINIMUM_TAKER_BUY_SHARE_PCT
            and candle_shape_context["upperWickRatio"] >= BUYER_ABSORPTION_MINIMUM_UPPER_WICK_RATIO
            and close_location < BUYER_ABSORPTION_MAXIMUM_CLOSE_LOCATION
            and not phase_context["breakoutHolding"]
        )

        feature_core = _build_scanner_feature_core(
            ticker=ticker,
            cutoff_time_ms=cutoff_time_ms,
            historical=historical,
            phase_context=phase_context,
            oi_context=oi_context,
            funding_rate=funding_rate,
            funding_data_available=funding_data_available,
            spot_symbol=spot_symbol,
            spot_rvol=spot_rvol,
            spot_status=spot_status,
            spot_data_quality=spot_data_quality,
            spot_universe_available=spot_universe_available,
            positioning=positioning,
            positioning_score=positioning_score,
            funding_modifier=funding_modifier,
            risk_modifier=risk_modifier,
            breakout_extension_atr=breakout_extension_atr,
            candle_shape_context=candle_shape_context,
            excess_volatility_risk=excess_volatility_risk,
            buyer_absorption_risk=buyer_absorption_risk,
            leverage_only_move=leverage_only_move,
        )
        result = _build_legacy_candidate_result(
            feature_core,
            scanned_at=scanned_at,
            historical=historical,
            breakout_score=phase_context["breakoutScore"],
            hourly_trend_score=hourly["trendScore"],
            spot_score=spot_score,
            funding_label=funding_label,
            funding_warning=funding_warning,
            positioning_reason=positioning_reason,
            positioning_warning=positioning_warning,
        )

        # PROD-4 is evaluated only after the full Phase-1 candidate has been
        # materialized.  Its output is a LONG-consumer sidecar; it may never
        # remove this canonical observation or stop post-entry/reversal data.
        prod4_feature_context = derive_prod4_feature_context(
            result,
            phase_context["closed15m"],
            analysis_time_ms=analysis_cutoff_time,
        )
        result["prod4FeatureContext"] = copy.deepcopy(prod4_feature_context)
        for field in (
            "priceChange45mPct", "last30mPct", "prior30mPct",
            "nonOverlapping30mAccelerationPctPoints",
            "momentum1hNowPct", "momentum1h30mAgoPct",
            "rolling1hMomentumDelta30mPctPoints",
            "recoveryFromRecentLowAtr",
            "spotToFuturesRvolRatio",
        ):
            result[field] = prod4_feature_context.get(field)
        result.update(build_prod4_candidate_contract(
            result,
            enforcement_enabled=PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED,
        ))

        shadow = calculate_shadow_scores(extract_shadow_score_features(result))
        result.update({
            "scores": shadow["scores"],
            "scoreDetails": shadow["scoreDetails"],
            "scoreVersion": SHADOW_SCORE_VERSION,
            "decisionScoreVersion": LEGACY_SCORE_VERSION,
        })
        result.update(classify_opportunity(extract_opportunity_features(result)))
        result["opportunityTypeChanged"] = False
        phase = infer_market_phase_candidate(
            extract_market_phase_features(result), None, {"latestMarketPhase": "IGNITION"}
        )
        result.update({
            "marketPhaseCandidate": phase["candidate"],
            "marketPhase": "IGNITION",
            "marketPhaseReasonCodes": copy.deepcopy(phase["reasonCodes"]),
            "phaseConfirmationCount": 0,
            "marketPhaseVersion": MARKET_PHASE_VERSION,
            "marketPhaseChanged": False,
        })
        if isinstance(market_structure_history, dict):
            full_15m = [
                candle for candle in market_structure_history.get("15m", [])
                if int(candle[6]) < int(cutoff_time_ms)
            ]
            full_1h = [
                candle for candle in market_structure_history.get("1h", [])
                if int(candle[6]) < int(cutoff_time_ms)
            ]
            macro_1h = [
                candle for candle in market_structure_history.get("research1h", full_1h)
                if int(candle[6]) < int(cutoff_time_ms)
            ]
            research_15m = [
                candle for candle in market_structure_history.get(
                    "research15m", full_15m
                )
                if int(candle[6]) < int(cutoff_time_ms)
            ]
            macro_4h = [
                candle for candle in market_structure_history.get("4h", [])
                if int(candle[6]) < int(cutoff_time_ms)
            ]
            result.update(run_in_request_stage(
                "MARKET_STRUCTURE",
                build_market_structure_shadow_from_history,
                full_15m, full_1h, cutoff_time_ms, latest_close,
                history_scope=MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
                research_candles_15m=research_15m,
                macro_candles_1h=macro_1h,
                candles_4h=macro_4h,
                listing_start_ms=market_structure_history.get("listingStartMs"),
                research_acquisition_start_ms_by_timeframe=(
                    market_structure_history.get(
                        "researchAcquisitionStartMsByTimeframe"
                    )
                ),
                research_acquisition_by_timeframe=(
                    market_structure_history.get(
                        "researchAcquisitionByTimeframe"
                    )
                ),
                research_history_errors_by_timeframe=(
                    market_structure_history.get(
                        "researchHistoryErrorsByTimeframe"
                    )
                ),
            ))
        else:
            result.update(run_in_request_stage(
                "MARKET_STRUCTURE",
                build_market_structure_shadow,
                symbol, cutoff_time_ms, latest_close, historical,
                listing_start_ms=listing_start_ms,
            ))
        if not historical:
            result["_liveOperationRaw"] = {
                "candles15m": copy.deepcopy(phase_context["closed15m"]),
                "oiRecords": copy.deepcopy(ordered_oi_history),
                "rvol15m": phase_1.get("_liveOperationRvol15m"),
            }
        finalize_role_policy_status(result)
        return build_candidate_observation(result)
    except QuotaEmergencyError:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        failed = {"error": f"{symbol}: {error}", "symbol": symbol}
        if not historical:
            failed["_liveOperationRvol15m"] = phase_1.get(
                "_liveOperationRvol15m"
            )
        return failed


def _post_entry_historical_ticker_from_hourly(symbol, hourly_klines):
    if len(hourly_klines) < HISTORICAL_VOLUME_WINDOW_HOURS:
        return None
    recent_24 = hourly_klines[-HISTORICAL_VOLUME_WINDOW_HOURS:]
    first_open = float(recent_24[0][1])
    last_close = float(recent_24[-1][4])
    if first_open == 0:
        return None
    return {
        "symbol": symbol,
        "lastPrice": str(last_close),
        "quoteVolume": str(sum(float(candle[7]) for candle in recent_24)),
        "priceChangePercent": str((last_close - first_open) / first_open * 100),
    }


def _post_entry_latest_closed_15m_bar(latest):
    return {
        "openTimeMs": int(latest[0]),
        "closeTimeMs": int(latest[6]),
        "open": float(latest[1]),
        "high": float(latest[2]),
        "low": float(latest[3]),
        "close": float(latest[4]),
        "volume": float(latest[5]),
        "quoteVolume": float(latest[7]),
    }


def _post_entry_research_oi_context(raw_oi_history, analysis_time_ms):
    context = build_oi_feature_context(raw_oi_history, analysis_time_ms)
    reasons = []
    window = context.get("openInterestWindowMinutes")
    usable = (
        context.get("sampleCount", 0) >= OI_SAMPLE_COUNT
        and isinstance(window, (int, float)) and not isinstance(window, bool)
        and OI_WINDOW_MINIMUM_MINUTES <= float(window) <= OI_WINDOW_MAXIMUM_MINUTES
        and context.get("openInterestOldest") not in {None, 0}
        and context.get("oiChangeAvailable") is True
    )
    if not usable:
        context = copy.deepcopy(context)
        context["openInterestChange1hPct"] = None
        context["oiChangeAvailable"] = False
        reasons.append("OI_WINDOW_MISALIGNED")
    return context, reasons


def _post_entry_research_derived(
    feature_core, *, breakout_score, hourly_trend_score, spot_score,
    funding_label, funding_warning, positioning_reason, positioning_warning,
):
    """Current-time descriptive enrichments; no lifecycle/status mutation."""
    derived = {
        "legacyScore": None,
        "scoreBreakdown": None,
        "setupType": None,
        "scores": None,
        "scoreDetails": None,
        "scoreVersion": SHADOW_SCORE_VERSION,
        "decisionScoreVersion": LEGACY_SCORE_VERSION,
        "opportunityType": None,
        "opportunityTags": [],
        "opportunityReasonCodes": [],
        "classificationQuality": None,
        "opportunityClassificationVersion": OPPORTUNITY_CLASSIFICATION_VERSION,
        "marketPhaseCandidate": None,
        "marketPhase": None,
        "marketPhaseReasonCodes": [],
        "phaseConfirmationCount": None,
        "marketPhaseVersion": MARKET_PHASE_VERSION,
    }
    # The legacy score needs all arithmetic inputs, especially positioning/OI.
    arithmetic_fields = (
        "quoteVolume24h", "normalizedMove1h", "relativeVolume15m",
        "positioningScore", "fundingModifier", "riskModifier",
        "takerBuyShare15mPct", "openInterestChange1hPct",
    )
    if all(feature_core.get(field) is not None for field in arithmetic_fields):
        try:
            legacy = _build_legacy_candidate_result(
                feature_core,
                scanned_at=datetime.fromtimestamp(
                    feature_core["analysisTimeMs"] / 1000, timezone.utc
                ).isoformat(timespec="seconds"),
                historical=True,
                breakout_score=breakout_score,
                hourly_trend_score=hourly_trend_score,
                spot_score=spot_score,
                funding_label=funding_label,
                funding_warning=funding_warning,
                positioning_reason=positioning_reason,
                positioning_warning=positioning_warning,
            )
            derived.update({
                "legacyScore": legacy.get("legacyScore"),
                "scoreBreakdown": copy.deepcopy(legacy.get("scoreBreakdown")),
                "setupType": legacy.get("setupType"),
            })
        except (KeyError, TypeError, ValueError):
            pass

    shadow = calculate_shadow_scores(extract_shadow_score_features(feature_core))
    derived["scores"] = shadow["scores"]
    derived["scoreDetails"] = shadow["scoreDetails"]
    opportunity = classify_opportunity(extract_opportunity_features(feature_core))
    for key in (
        "opportunityType", "opportunityTags", "opportunityReasonCodes",
        "classificationQuality", "opportunityClassificationVersion",
    ):
        derived[key] = copy.deepcopy(opportunity.get(key))
    # Market phase candidate/confirmation is temporal state.  A stateless point fetch
    # must not masquerade as a fresh IGNITION observation on every snapshot.
    # Stage 5 will replay the state machine sequentially across the collected path.
    derived["marketPhaseCandidate"] = None
    derived["marketPhase"] = None
    derived["marketPhaseReasonCodes"] = [
        "MARKET_PHASE_TEMPORAL_CONTEXT_DEFERRED_TO_STAGE5"
    ]
    derived["phaseConfirmationCount"] = None
    return derived


def build_post_entry_point_in_time_observation(
    symbol, analysis_time_ms, *, spot_symbols, spot_catalog_available=True,
    market_structure_history=None, temporal_prefetch=None,
):
    """Acquire a filter-neutral, current-time-safe observation for Stage 4."""
    if not isinstance(symbol, str) or not symbol:
        raise ValueError("symbol non-empty str olmalıdır.")
    if isinstance(analysis_time_ms, bool) or not isinstance(analysis_time_ms, int) or analysis_time_ms < 0:
        raise ValueError("analysis_time_ms non-negative int olmalıdır.")

    # The batch scanner has already acquired a causal 15m/1h history pair for
    # every registered lifecycle symbol, including the complete post-entry tail.
    # Slice that immutable run-local history exactly like the endpoint's
    # ``limit=200`` response. If coverage cannot be proven, keep the original
    # point-in-time request path as a correctness-first fallback.
    prepared_history = _PreparedObservationHistory(market_structure_history, analysis_time_ms)
    if prepared_history.covers:
        cached_history_15m = prepared_history.closed["15m"]
        cached_history_1h = prepared_history.closed["1h"]
        closed_15m_full = cached_history_15m[-MARKET_STRUCTURE_FETCH_LIMIT:]
        closed_1h_full = cached_history_1h[-MARKET_STRUCTURE_FETCH_LIMIT:]
    else:
        closed_15m_full = get_futures_klines(
            symbol, "15m", MARKET_STRUCTURE_FETCH_LIMIT,
            analysis_time_ms, historical=True,
        )
        closed_1h_full = get_futures_klines(
            symbol, "1h", MARKET_STRUCTURE_FETCH_LIMIT,
            analysis_time_ms, historical=True,
        )
    if len(closed_15m_full) < MINIMUM_CLOSED_15M_CANDLES:
        raise PostEntryCollectionIrrecoverableError(
            f"15m history yetersiz: {len(closed_15m_full)}"
        )
    if any(int(candle[6]) >= analysis_time_ms for candle in closed_15m_full):
        raise ValueError("Post-entry 15m history future candle içeriyor.")
    if any(int(candle[6]) >= analysis_time_ms for candle in closed_1h_full):
        raise ValueError("Post-entry 1h history future candle içeriyor.")
    if not prepared_history.covers and not _market_structure_history_contiguous_through(
        {"15m": closed_15m_full, "1h": closed_1h_full}, analysis_time_ms
    ):
        raise PostEntryCollectionIrrecoverableError(
            "15m/1h history beklenen kapanış boundary'sine kadar "
            "kesintisiz değil."
        )

    closed_15m = closed_15m_full[-30:]
    phase_context = _build_phase1_15m_feature_context(closed_15m)
    _extend_phase1_breakout_rvol_features(phase_context)
    latest = phase_context["latest"]
    latest_close = phase_context["latestClose"]
    candle_shape = build_candle_shape_feature_context(latest)
    base = _phase_context_base_features(phase_context)
    quality_reasons = []
    missing_features = []
    quality_by_family = {
        "price": "COMPLETE", "momentum": "COMPLETE", "volume": "COMPLETE",
        "orderFlow": "COMPLETE", "oi": "COMPLETE", "funding": "COMPLETE",
        "spot": "COMPLETE", "latestClosed15mBar": "COMPLETE",
        "marketStructure15m": "COMPLETE", "marketStructure1h": "COMPLETE",
    }

    ticker = _post_entry_historical_ticker_from_hourly(symbol, closed_1h_full)
    price_group = {
        "quoteVolume24h": None if ticker is None else float(ticker["quoteVolume"]),
        "priceChange24hPct": None if ticker is None else float(ticker["priceChangePercent"]),
        "priceChange1hPct": phase_context.get("priceChange"),
    }
    if ticker is None:
        quality_by_family["price"] = "PARTIAL"
        missing_features.extend(["quoteVolume24h", "priceChange24hPct"])
        quality_reasons.append("INSUFFICIENT_24H_HISTORY")
    if phase_context.get("priceChange") is None:
        quality_by_family["momentum"] = "PARTIAL"
        missing_features.append("priceChange1hPct")
        quality_reasons.append("PRICE_CHANGE_UNAVAILABLE")

    hourly = calculate_hourly_metrics(closed_1h_full[-HISTORICAL_HOURLY_FETCH_LIMIT:])
    if hourly is None:
        hourly_features = {
            key: None for key in (
                "normalizedMove1h", "atr14_1h", "atrPct1h", "smaAtr14_1h",
                "smaAtrPct1h", "ema20_1h", "ema50_1h", "emaDistanceAtr", "trend1h",
            )
        }
        hourly_trend_score = 0
        quality_by_family["momentum"] = "PARTIAL"
        missing_features.extend(hourly_features)
        quality_reasons.append("INSUFFICIENT_1H_HISTORY")
    else:
        hourly_features = build_hourly_feature_context(
            latest_close=latest_close,
            close_4_candles_ago=phase_context["close4CandlesAgo"],
            hourly=hourly,
        )
        hourly_trend_score = hourly["trendScore"]
        phase_context.update({
            "hourly": hourly,
            "hourlyFeatures": hourly_features,
            "normalizedMove": hourly_features["normalizedMove1h"],
        })

    raw_oi = get_open_interest_history(symbol, analysis_time_ms)
    oi_context, oi_reasons = _post_entry_research_oi_context(raw_oi, analysis_time_ms)
    if oi_reasons:
        quality_by_family["oi"] = "PARTIAL"
        missing_features.append("openInterestChange1hPct")
        quality_reasons.extend(oi_reasons)

    funding_rate = (
        get_historical_funding_rate(symbol, analysis_time_ms)
        if temporal_prefetch is None else temporal_prefetch.resolve_funding(
            symbol, analysis_time_ms,
            lambda: get_historical_funding_rate(symbol, analysis_time_ms),
        )
    )
    funding_available = funding_rate is not None
    if not funding_available:
        quality_by_family["funding"] = "PARTIAL"
        missing_features.append("fundingRatePct")
        quality_reasons.append("FUNDING_UNAVAILABLE")
    funding_modifier, funding_label, funding_warning = funding_details(funding_rate)

    spot_symbol = SPOT_SYMBOL_ALIASES.get(symbol, symbol)
    if spot_catalog_available:
        direct_spot = lambda: spot_confirmation(
            spot_symbol, spot_symbols, analysis_time_ms,
            int(latest[0]), historical=True,
        )
        if temporal_prefetch is None:
            spot_rvol, spot_status, spot_score = direct_spot()
        else:
            spot_rvol, spot_status, spot_score = temporal_prefetch.resolve_spot(
                symbol, analysis_time_ms, direct=direct_spot,
                evaluate_cached=lambda candles: spot_confirmation_from_candles(
                    candles, int(latest[0])
                ),
            )
    else:
        spot_rvol, spot_status, spot_score = None, "UNAVAILABLE", 0
    if spot_status == "NO_SPOT_PAIR":
        spot_data_quality = "NOT_APPLICABLE"
        spot_data_available = False
        time_alignment_available = True
        quality_by_family["spot"] = "NOT_APPLICABLE"
    elif spot_status in {"UNAVAILABLE", "TIME_MISMATCH"}:
        spot_data_quality = "UNAVAILABLE"
        spot_data_available = False
        time_alignment_available = spot_status != "TIME_MISMATCH"
        quality_by_family["spot"] = "PARTIAL"
        missing_features.append("spotRvol15m")
        quality_reasons.append("SPOT_DATA_UNAVAILABLE")
        if spot_status == "TIME_MISMATCH":
            missing_features.append("spotTimeAlignment")
            quality_reasons.append("SPOT_TIME_MISMATCH")
    else:
        spot_data_quality = "AVAILABLE"
        spot_data_available = True
        time_alignment_available = True

    oi_change = oi_context.get("openInterestChange1hPct")
    positioning = positioning_score = risk_modifier = None
    positioning_reason = positioning_warning = None
    if oi_change is not None and base.get("takerBuyShare1hPct") is not None:
        positioning, positioning_score, risk_modifier, positioning_reason, positioning_warning = positioning_details(
            oi_change, funding_rate, base.get("takerBuyShare1hPct"),
            phase_context["breakoutHolding"], candle_shape["closeLocation"],
        )
    else:
        missing_features.extend(["positioningScenario", "positioningScore", "riskModifier"])
        quality_reasons.append("POSITIONING_UNAVAILABLE_WITHOUT_OI_CHANGE")

    breakout_extension_atr = None
    if phase_context["breakoutHolding"] and hourly is not None:
        breakout_extension_atr = (
            latest_close - phase_context["breakoutLevel"]
        ) / hourly["atr14_1h"]

    normalized_move = hourly_features.get("normalizedMove1h")
    excess_volatility_risk = (
        None if normalized_move is None
        else normalized_move >= EXCESS_VOLATILITY_NORMALIZED_MOVE_ATR
    )
    if excess_volatility_risk is None:
        missing_features.append("excessVolatilityRisk")

    futures_rvol = phase_context.get("futuresRvol")
    leverage_only_move = (
        False if spot_status == "NO_SPOT_PAIR"
        else None if futures_rvol is None or (spot_rvol is None and not spot_data_available)
        else futures_rvol >= LEVERAGE_ONLY_MIN_FUTURES_RVOL
             and spot_rvol is not None and spot_rvol < LEVERAGE_ONLY_MAXIMUM_SPOT_RVOL
    )
    if leverage_only_move is None:
        missing_features.append("leverageOnlyMove")

    taker_share_15m = base.get("takerBuyShare15mPct")
    if (
        candle_shape["upperWickRatio"] is None or taker_share_15m is None
        or candle_shape["closeLocation"] is None
    ):
        buyer_absorption_risk = None
        missing_features.append("buyerAbsorptionRisk")
    else:
        buyer_absorption_risk = (
            taker_share_15m >= BUYER_ABSORPTION_MINIMUM_TAKER_BUY_SHARE_PCT
            and candle_shape["upperWickRatio"] >= BUYER_ABSORPTION_MINIMUM_UPPER_WICK_RATIO
            and candle_shape["closeLocation"] < BUYER_ABSORPTION_MAXIMUM_CLOSE_LOCATION
            and not phase_context["breakoutHolding"]
        )

    if phase_context.get("futuresRvol") is None:
        quality_by_family["volume"] = "PARTIAL"
        missing_features.append("relativeVolume15m")
        quality_reasons.append("RVOL_UNAVAILABLE")
    if any(base.get(key) is None for key in (
        "takerBuyShare15mPct", "takerBuyShare1hPct", "cvdProxy1hQuote",
        "cvdDeltaRatio1hPct", "cvdDirection", "takerDeltaDirection",
    )):
        quality_by_family["orderFlow"] = "PARTIAL"
        quality_reasons.append("ORDER_FLOW_UNAVAILABLE")
        for key in (
            "takerBuyShare15mPct", "takerBuyShare1hPct", "cvdProxy1hQuote",
            "cvdDeltaRatio1hPct", "cvdDirection", "takerDeltaDirection",
        ):
            if base.get(key) is None:
                missing_features.append(key)

    breakout_features = _phase_context_breakout_features(phase_context)
    breakout_group = {
        key: copy.deepcopy(breakout_features.get(key))
        for key in (
            "breakout", "breakoutLevel", "breakoutHolding", "barsSinceBreakout",
            "breakoutFreshness", "breakoutObservationWindow", "breakoutAttempts",
            "initialVisibleBreakoutAttempt", "latestBreakoutAttempt",
            "initialBreakoutLevel", "latestBreakoutLevel", "initialSetupHolding",
            "latestBreakoutAttemptHolding", "breakoutAttemptCount", "retestCount",
        )
    }
    breakout_group["breakoutExtensionAtr"] = breakout_extension_atr

    missing_features = list(dict.fromkeys(missing_features))
    data_quality = "PARTIAL" if missing_features else "COMPLETE"
    core = build_feature_snapshot_core(
        identity={
            "symbol": symbol,
            "analysisTimeMs": analysis_time_ms,
            "analysisPrice": latest_close,
            "currentPrice": latest_close,
            "signalCandleOpenTime": int(latest[0]),
            "signalCandleCloseTime": int(latest[6]),
        },
        price=price_group,
        hourly=hourly_features,
        volume_order_flow={
            "relativeVolume15m": phase_context.get("futuresRvol"),
            "rvolBasis": "LATEST_CANDLE",
            "rvolCandleOpenTime": int(latest[0]),
            "breakoutCandleRvol15m": phase_context.get("breakoutCandleRvol"),
            "breakoutCandleOpenTime": phase_context.get("breakoutCandleOpenTime"),
            "takerBuyShare15mPct": base.get("takerBuyShare15mPct"),
            "takerBuyShare1hPct": base.get("takerBuyShare1hPct"),
            "cvdProxy1hQuote": base.get("cvdProxy1hQuote"),
            "cvdDeltaRatio1hPct": base.get("cvdDeltaRatio1hPct"),
            "cvdDirection": base.get("cvdDirection"),
            "takerDeltaDirection": base.get("takerDeltaDirection"),
        },
        oi={key: oi_context.get(key) for key in (
            "openInterestChange1hPct", "openInterestOldest", "openInterestLatest",
            "openInterestValueOldest", "openInterestValueLatest",
            "openInterestLatestTimestamp", "openInterestCutoffTime",
            "openInterestWindowMinutes", "oiDataAvailable", "oiChangeAvailable",
            "oiSampleCount", "oiNow", "oi15mAgo", "oi30mAgo",
            "oiReturn15m", "absOiReturn15m", "oiDirection",
            "oiAcceleration15",
        )},
        funding={
            "fundingRatePct": funding_rate,
            "fundingDataAvailable": funding_available,
        },
        spot={
            "spotSymbol": spot_symbol,
            "spotRvol15m": spot_rvol,
            "spotConfirmation": spot_status,
            "spotDataQuality": spot_data_quality,
            "spotDataAvailable": spot_data_available,
            "spotPairAvailable": (
                None if not spot_catalog_available else spot_status != "NO_SPOT_PAIR"
            ),
            "spotObservationAvailable": spot_rvol is not None,
            "spotUnavailableReason": (
                None if spot_rvol is not None else
                "SPOT_CATALOG_UNAVAILABLE" if not spot_catalog_available else spot_status
            ),
            "spotContextState": "SPOT_UNKNOWN",
            "spotRvol15mNow": spot_rvol,
            "futuresRvol15mNow": phase_context.get("futuresRvol"),
            "timeAlignmentAvailable": time_alignment_available,
        },
        breakout=breakout_group,
        candle_shape=candle_shape,
        positioning={
            "positioningScenario": positioning,
            "positioningScore": positioning_score,
            "fundingModifier": funding_modifier,
            "riskModifier": risk_modifier,
            "excessVolatilityRisk": excess_volatility_risk,
            "buyerAbsorptionRisk": buyer_absorption_risk,
            "leverageOnlyMove": leverage_only_move,
        },
        quality={
            "dataQuality": data_quality,
            "missingFeatures": missing_features,
        },
    )
    core = feature_snapshot_json_contract(core)

    if prepared_history.contiguous:
        ms_15m = prepared_history.closed["15m"]
        ms_1h = prepared_history.closed["1h"]
        research_1h = prepared_history.research("research1h", ms_1h)
        research_15m = prepared_history.research("research15m", ms_15m)
        research_4h = prepared_history.research("4h", [])
        ms_shadow = build_market_structure_shadow_from_history(
            ms_15m, ms_1h, analysis_time_ms, latest_close,
            history_scope=MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
            research_candles_15m=research_15m,
            macro_candles_1h=research_1h,
            candles_4h=research_4h,
            listing_start_ms=market_structure_history.get("listingStartMs"),
            research_acquisition_start_ms_by_timeframe=market_structure_history.get(
                "researchAcquisitionStartMsByTimeframe"
            ),
            research_acquisition_by_timeframe=market_structure_history.get(
                "researchAcquisitionByTimeframe"
            ),
            research_history_errors_by_timeframe=market_structure_history.get(
                "researchHistoryErrorsByTimeframe"
            ),
        )
    else:
        # Coverage that is stale, malformed or internally gapped must not leak
        # into the full-history projection after the point-level fallback ran.
        ms_shadow = build_market_structure_shadow_from_history(
            closed_15m_full, closed_1h_full, analysis_time_ms, latest_close
        )
    ms_status = ms_shadow.get("marketStructureStatus")
    if ms_status != MARKET_STRUCTURE_STATUS_AVAILABLE:
        quality_by_family["marketStructure15m"] = ms_status or "UNAVAILABLE"
        quality_by_family["marketStructure1h"] = ms_status or "UNAVAILABLE"
        quality_reasons.extend(
            ms_shadow.get("marketStructureQualityReasons") or ["MARKET_STRUCTURE_UNAVAILABLE"]
        )
        data_quality = "PARTIAL"

    derived = _post_entry_research_derived(
        core,
        breakout_score=phase_context["breakoutScore"],
        hourly_trend_score=hourly_trend_score,
        spot_score=spot_score,
        funding_label=funding_label,
        funding_warning=funding_warning,
        positioning_reason=positioning_reason,
        positioning_warning=positioning_warning,
    )
    if derived.get("marketPhase") is None:
        quality_reasons.append("MARKET_PHASE_TEMPORAL_CONTEXT_DEFERRED_TO_STAGE5")

    return {
        "featureCore": core,
        "derived": derived,
        "latestClosed15mBar": _post_entry_latest_closed_15m_bar(latest),
        "marketStructureShadow": ms_shadow,
        "marketStructureConfigHash": MARKET_STRUCTURE_CONFIG.config_hash(),
        "dataQuality": data_quality,
        "missingFeatures": missing_features,
        "qualityReasons": list(dict.fromkeys(quality_reasons)),
        "qualityByFamily": quality_by_family,
    }


def _post_entry_request_counts(metrics):
    snapshot = metrics.snapshot()
    logical = (
        snapshot.get("historicalTickerRequestCount", 0)
        + snapshot.get("futures15mRequestCount", 0)
        + snapshot.get("futures5mRequestCount", 0)
        + snapshot.get("futures1mRequestCount", 0)
        + snapshot.get("fundingRequestCount", 0)
        + snapshot.get("openInterestRequestCount", 0)
        + snapshot.get("spotKlineRequestCount", 0)
        + snapshot.get("outcomeRequestCount", 0)
    )
    return {
        "postEntryRequestCount": logical,
        "postEntry15mRequestCount": snapshot.get("futures15mRequestCount", 0),
        "postEntry5mRequestCount": snapshot.get("futures5mRequestCount", 0),
        "postEntry1mRequestCount": snapshot.get("futures1mRequestCount", 0),
        "postEntry1hRequestCount": snapshot.get("historicalTickerRequestCount", 0),
        "postEntryOiRequestCount": snapshot.get("openInterestRequestCount", 0),
        "postEntryFundingRequestCount": snapshot.get("fundingRequestCount", 0),
        "postEntrySpotRequestCount": snapshot.get("spotKlineRequestCount", 0),
        # startTime paginated kline requests are exclusive to the fallback
        # MarketStructure history acquisition inside this research scope.
        "postEntryMarketStructureHistoryRequestCount": snapshot.get(
            "outcomeRequestCount", 0
        ),
        "postEntryRetryCount": snapshot.get("retryCount", 0),
        "postEntryRateLimitCount": snapshot.get("rateLimitCount", 0),
    }


def _restore_post_entry_request_counts(metrics, counts):
    if not counts:
        return
    metrics.restore({
        "historicalTickerRequestCount": counts.get("postEntry1hRequestCount", 0),
        "futures15mRequestCount": counts.get("postEntry15mRequestCount", 0),
        "futures5mRequestCount": counts.get("postEntry5mRequestCount", 0),
        "futures1mRequestCount": counts.get("postEntry1mRequestCount", 0),
        "fundingRequestCount": counts.get("postEntryFundingRequestCount", 0),
        "openInterestRequestCount": counts.get("postEntryOiRequestCount", 0),
        "spotKlineRequestCount": counts.get("postEntrySpotRequestCount", 0),
        "outcomeRequestCount": counts.get(
            "postEntryMarketStructureHistoryRequestCount", 0
        ),
        "retryCount": counts.get("postEntryRetryCount", 0),
        "rateLimitCount": counts.get("postEntryRateLimitCount", 0),
    })


def _legacy_post_entry_quota_safety_seed(artifact):
    """Upgrade the v1.0 safety snapshot into an exact live-state seed."""
    if not artifact:
        return None
    safety = artifact.get("quotaSafety") or {}
    generated_at = artifact.get("generatedAtUtc")
    try:
        observed_at = datetime.fromisoformat(str(generated_at)).timestamp()
    except (TypeError, ValueError):
        observed_at = None
    reported_usage = {}
    used_weight = safety.get("futuresUsedWeight1m")
    if isinstance(used_weight, (int, float)) and observed_at is not None:
        reported_usage["X-MBX-USED-WEIGHT-1M"] = {
            "value": float(used_weight),
            "observedAtEpoch": observed_at,
        }
    special_timestamps = {}
    for quota_name, field, limit in (
        ("FUNDING_HISTORY_5M", "fundingRequestsLast5m", 500),
        ("OPEN_INTEREST_HISTORY_5M", "oiRequestsLast5m", 1000),
    ):
        count = safety.get(field)
        if isinstance(count, (int, float)) and observed_at is not None:
            bounded = min(max(0, int(count)), limit)
            special_timestamps[quota_name] = [observed_at] * bounded
    return {
        "generatedAtUtc": generated_at,
        "generalWeight": {"limit": safety.get("futuresWeightLimit1m")},
        "resumeState": {
            "reportedUsage": reported_usage,
            "specialQuotaTimestamps": special_timestamps,
        },
    }


@contextmanager
def post_entry_collection_request_scope(
    parallel_config=None, *, run_id=None, quota_seed=None, run_dir=None,
    cancellation_token=None, general_weight_limit_1m=None,
):
    """Isolate Stage-4 requests from legacy scanner quota/profile metrics."""
    global ACTIVE_REQUEST_METRICS, ACTIVE_RATE_LIMIT_TELEMETRY
    global ACTIVE_ENDPOINT_LIMITERS, ACTIVE_PARALLEL_PROFILE_NAME
    global ACTIVE_REQUEST_CANCELLATION_TOKEN
    previous_metrics = ACTIVE_REQUEST_METRICS
    previous_telemetry = ACTIVE_RATE_LIMIT_TELEMETRY
    previous_limiters = ACTIVE_ENDPOINT_LIMITERS
    previous_profile = ACTIVE_PARALLEL_PROFILE_NAME
    previous_cancellation_token = ACTIVE_REQUEST_CANCELLATION_TOKEN
    research_metrics = RequestMetrics()
    research_telemetry = None
    research_limiters = None
    previous_artifact = {}
    if run_dir is not None:
        artifact_path = Path(run_dir) / POST_ENTRY_API_QUOTA_SUMMARY_FILENAME
        if artifact_path.exists():
            previous_artifact = load_json_file(artifact_path, {})
            _restore_post_entry_request_counts(
                research_metrics, previous_artifact.get("requestCounts")
            )
    if parallel_config is not None:
        cancellation_token = cancellation_token or PostEntryCancellationToken()
        research_telemetry = RateLimitTelemetry(
            telemetry_mode=TELEMETRY_SUMMARY,
            quota_mode=QUOTA_FIXED_PROFILE,
            run_id=f"{run_id or 'post-entry'}-research",
        )
        previous_telemetry_summary = previous_artifact.get("telemetrySummary")
        if previous_telemetry_summary:
            research_telemetry.restore_summary(previous_telemetry_summary)
        elif previous_artifact:
            research_telemetry.restore_safety_state(
                _legacy_post_entry_quota_safety_seed(previous_artifact)
            )
        if quota_seed and not previous_artifact:
            # Scanner traffic shares the live Binance/IP quota windows, but its
            # historical aggregates must stay outside research request totals.
            # A resumed research artifact already contains that scanner seed;
            # applying it again would double-count live funding/OI windows.
            research_telemetry.restore_safety_state(quota_seed)
        if general_weight_limit_1m is not None:
            research_telemetry.set_general_weight_limit_1m(
                general_weight_limit_1m
            )
        research_telemetry.set_runtime_context(
            profile_name="POST_ENTRY_RESEARCH",
            point_index=None,
            stage="POST_ENTRY_COLLECTION",
        )
        research_limiters = EndpointConcurrencyRegistry(parallel_config)
    scope_state = PostEntryRequestScopeState(
        research_metrics, research_telemetry, cancellation_token
    )
    quota_artifact_lock = threading.Lock()

    def persist_quota_artifact(telemetry_summary, *, checkpoint_kind):
        quota_artifact = {
            "schemaVersion": "1.1",
            "generatedAtUtc": datetime.now(timezone.utc).isoformat(
                timespec="seconds"
            ),
            "stage": "POST_ENTRY_COLLECTION",
            "parallelProfile": "POST_ENTRY_RESEARCH",
            "postEntryWorkers": parallel_config.post_entry_workers,
            "scannerQuotaSeeded": bool(quota_seed),
            "resumedFromArtifact": bool(previous_artifact),
            "checkpointKind": checkpoint_kind,
            "requestCounts": _post_entry_request_counts(research_metrics),
            "quotaTelemetry": copy.deepcopy(
                (telemetry_summary.get("byStage") or {}).get(
                    "POST_ENTRY_COLLECTION", {}
                )
            ),
            "quotaSafety": research_telemetry.current_safety_snapshot(),
            "resumeState": copy.deepcopy(
                telemetry_summary.get("resumeState") or {}
            ),
            "telemetrySummary": telemetry_summary,
        }
        scope_state.quota_summary = quota_artifact
        if run_dir is not None:
            write_json_file(
                Path(run_dir) / POST_ENTRY_API_QUOTA_SUMMARY_FILENAME,
                quota_artifact,
            )
        return quota_artifact

    def checkpoint_quota_artifact():
        if research_telemetry is None:
            return None
        with quota_artifact_lock:
            return persist_quota_artifact(
                research_telemetry.checkpoint(), checkpoint_kind="IN_PROGRESS"
            )

    scope_state.checkpoint_callback = checkpoint_quota_artifact
    ACTIVE_REQUEST_METRICS = research_metrics
    ACTIVE_RATE_LIMIT_TELEMETRY = research_telemetry
    ACTIVE_ENDPOINT_LIMITERS = research_limiters
    ACTIVE_REQUEST_CANCELLATION_TOKEN = cancellation_token
    ACTIVE_PARALLEL_PROFILE_NAME = "POST_ENTRY_RESEARCH"
    try:
        with request_stage_scope("POST_ENTRY_COLLECTION"):
            yield scope_state
    finally:
        active_exception = sys.exc_info()[0] is not None
        try:
            if research_telemetry is not None:
                with quota_artifact_lock:
                    persist_quota_artifact(
                        research_telemetry.finalize(), checkpoint_kind="FINAL"
                    )
        except Exception:
            if not active_exception:
                raise
        finally:
            ACTIVE_REQUEST_METRICS = previous_metrics
            ACTIVE_RATE_LIMIT_TELEMETRY = previous_telemetry
            ACTIVE_ENDPOINT_LIMITERS = previous_limiters
            ACTIVE_REQUEST_CANCELLATION_TOKEN = previous_cancellation_token
            ACTIVE_PARALLEL_PROFILE_NAME = previous_profile

def load_json_file(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"{path.name} okunamadı; mevcut geçmiş korunuyor: {error}") from error


def write_json_file(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    # Preserve the historical byte contract while making the temporary file
    # durable before its atomic replacement.
    encoded = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    with temporary.open("wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    fsync_parent_directory(path)


def migrate_legacy_history_record(record):
    record.setdefault("signalDirection", LONG)
    record.setdefault(
        "eligibilityVersion", LEGACY_CANDIDATE_ELIGIBILITY_VERSION
    )
    migrate_breakout_lifecycle_tracking(record)
    migrate_shadow_score_lifecycle(record)
    migrate_opportunity_lifecycle(record)
    migrate_market_phase_lifecycle(record)
    if "outcomes" in record and "outcomeTrackingStatus" in record:
        return
    close_time = record.get("signalCandleCloseTime")
    if close_time is None:
        record.setdefault("signalTimeMs", None)
        record.setdefault("signalTimeUtc", None)
        record.setdefault("initialSnapshot", None)
        record.setdefault("outcomes", None)
        record.setdefault("excursions", None)
        record.setdefault("outcomeSummary", None)
        record["outcomeTrackingStatus"] = "LEGACY_UNAVAILABLE"
        return
    contract = create_outcome_contract(int(close_time))
    record.update(contract)
    record.setdefault("initialSnapshot", None)
    record["outcomeTrackingStatus"] = "LEGACY_UNAVAILABLE"


def pending_outcome_due_times(record):
    due_times = [
        outcome["dueTimeMs"] for outcome in record.get("outcomes", {}).values()
        if outcome.get("status") == OUTCOME_PENDING
    ]
    signal_time_ms = record.get("signalTimeMs")
    for name, minutes in OUTCOME_EXCURSION_HORIZONS_MINUTES.items():
        excursion = record.get("excursions", {}).get(name)
        if excursion and excursion.get("status") == OUTCOME_PENDING:
            due_times.append(signal_time_ms + minutes * 60_000)
    return due_times


def update_pending_outcomes(server_time_ms):
    history = load_json_file(HISTORY_PATH, {"signals": []})
    stats = {
        "evaluatedHorizons": 0,
        "completedSignals": 0,
        "pendingSignals": 0,
        "failedSymbols": 0,
    }
    records_by_symbol = {}
    for record in history.get("signals", []):
        if record.get("outcomeTrackingStatus") == "LEGACY_UNAVAILABLE":
            continue
        if record.get("signalDirection") not in {LONG, SHORT}:
            continue
        if not isinstance(record.get("signalPrice"), (int, float)) or record["signalPrice"] <= 0:
            continue
        if not isinstance(record.get("signalTimeMs"), int):
            continue
        if not pending_outcome_due_times(record):
            continue
        records_by_symbol.setdefault(record.get("symbol"), []).append(record)

    evaluated_at = datetime.fromtimestamp(server_time_ms / 1000, timezone.utc).isoformat(timespec="seconds")
    for symbol, records in records_by_symbol.items():
        ready_records = [
            record for record in records
            if any(due_time <= server_time_ms for due_time in pending_outcome_due_times(record))
        ]
        if not ready_records:
            continue
        start_time_ms = min(record["signalTimeMs"] for record in ready_records)
        end_time_ms = max(
            due_time for record in ready_records for due_time in pending_outcome_due_times(record)
            if due_time <= server_time_ms
        )
        limit = max(1, min(1000, (end_time_ms - start_time_ms) // FIFTEEN_MINUTES_MS + 2))
        try:
            candles = get_outcome_klines(symbol, start_time_ms, end_time_ms, limit)
        except (KeyError, TypeError, ValueError, RuntimeError):
            stats["failedSymbols"] += 1
            continue
        completed_candles = [
            candle for candle in candles
            if int(candle[6]) + 1 <= server_time_ms
        ]
        candles_by_due_time = {int(candle[6]) + 1: candle for candle in completed_candles}

        for record in records:
            stats["evaluatedHorizons"] += evaluate_outcome_fields(
                record, candles_by_due_time, server_time_ms, evaluated_at
            )

    for records in records_by_symbol.values():
        for record in records:
            if record["outcomeTrackingStatus"] == "COMPLETED":
                stats["completedSignals"] += 1
            else:
                stats["pendingSignals"] += 1
    write_json_file(HISTORY_PATH, history)
    return stats


def sync_outcomes_to_results(results):
    history = load_json_file(HISTORY_PATH, {"signals": []})
    records_by_id = {
        record.get("signalId"): record
        for record in history.get("signals", [])
        if record.get("signalId") is not None
    }
    for item in results:
        signal_id = item.get("signalId")
        record = records_by_id.get(signal_id)
        if record is None:
            continue
        item.update({
            "signalDirection": record["signalDirection"],
            "signalTimeMs": record["signalTimeMs"],
            "signalTimeUtc": record["signalTimeUtc"],
            "outcomes": copy.deepcopy(record["outcomes"]),
            "excursions": copy.deepcopy(record["excursions"]),
            "outcomeSummary": copy.deepcopy(record["outcomeSummary"]),
            "outcomeTrackingStatus": record["outcomeTrackingStatus"],
        })


def build_historical_signals(results):
    signals = []
    for item in results:
        signal_id = f"{item['symbol']}-{item['signalTimeMs']}"
        observation = build_candidate_observation(
            _ensure_long_entry_contract(item),
            canonical_lifecycle={
                "signalId": signal_id,
                "signalTimeMs": item.get("signalTimeMs"),
                "signalPrice": item.get("signalPrice"),
            },
        )
        item.update({
            field: copy.deepcopy(observation.get(field))
            for field in (
                "candidateObservationVersion", "candidateObservationId",
                "candidateObservationTimeMs", "candidateObservationTimeSource",
                "candidateObservationEvidenceEligible",
                "marketEpisodeId", "marketEpisodeIdentitySource",
                "marketEpisodeSignalTimeMs", "marketEpisodeSignalPrice",
                "reverseShortEligibility", "candidateVisibility",
                "isolationInvariants",
            )
        })
        signals.append({
            "signalId": signal_id,
            "symbol": item["symbol"], "signalPrice": item["signalPrice"],
            "signalDirection": item["signalDirection"], "signalTimeMs": item["signalTimeMs"],
            "signalTimeUtc": item["signalTimeUtc"], "initialSnapshot": build_initial_snapshot(observation),
            "outcomes": copy.deepcopy(item["outcomes"]), "excursions": copy.deepcopy(item["excursions"]),
            "outcomeSummary": copy.deepcopy(item["outcomeSummary"]),
            "outcomeTrackingStatus": OUTCOME_PENDING,
            "eligibilityVersion": CANDIDATE_ELIGIBILITY_VERSION,
        })
    return signals


def _snapshot_model_version_token(model_version=None):
    value = str(model_version or MODEL_VERSION)
    return value if value.startswith("v") else f"v{value}"


def build_snapshot_id(symbol, effective_time_ms, model_version=None):
    return f"{_snapshot_model_version_token(model_version)}-{symbol}-{int(effective_time_ms)}"


def snapshot_trading_day(effective_time_ms):
    return datetime.fromtimestamp(
        int(effective_time_ms) / 1000, timezone.utc
    ).date().isoformat()


def snapshot_outcome_features(item):
    """Return raw technical/model-input features only."""
    return copy.deepcopy({
        field: item.get(field) for field in SNAPSHOT_OUTCOME_FEATURE_FIELDS
    })


def build_snapshot_prediction(item):
    """Build the raw prediction made at this exact observation time."""
    return {
        "legacyScore": item.get("legacyScore", item.get("score")),
        "scores": copy.deepcopy(item.get("scores", {})),
        "scoreVersion": item.get("scoreVersion"),
        "decisionScoreVersion": item.get("decisionScoreVersion"),
        "opportunityType": item.get("opportunityType"),
        "opportunityTags": copy.deepcopy(item.get("opportunityTags", [])),
        "opportunityReasonCodes": copy.deepcopy(
            item.get("opportunityReasonCodes", [])
        ),
        "classificationQuality": item.get("classificationQuality"),
        "opportunityClassificationVersion": item.get(
            "opportunityClassificationVersion"
        ),
        "marketPhaseCandidate": item.get("marketPhaseCandidate"),
        "marketPhaseReasonCodes": copy.deepcopy(
            item.get("marketPhaseReasonCodes", [])
        ),
        "marketPhaseVersion": item.get("marketPhaseVersion"),
        "dataQuality": item.get("dataQuality"),
    }


def build_snapshot_lifecycle_context(item, signal_event=None):
    """Build the effective lifecycle state accepted after shadow policies."""
    opportunity_view = item.get("lifecycleOpportunityClassification")
    opportunity_view = (
        opportunity_view if isinstance(opportunity_view, dict) else {}
    )
    phase_view = item.get("lifecycleMarketPhase")
    phase_view = phase_view if isinstance(phase_view, dict) else {}
    return {
        "signalEvent": signal_event or item.get("signalEvent"),
        "effectiveOpportunityType": opportunity_view.get(
            "latestOpportunityType", item.get("opportunityType")
        ),
        "effectiveOpportunityTags": copy.deepcopy(
            opportunity_view.get(
                "latestOpportunityTags", item.get("opportunityTags", [])
            )
        ),
        "effectiveOpportunityReasonCodes": copy.deepcopy(
            opportunity_view.get(
                "latestOpportunityReasonCodes",
                item.get("opportunityReasonCodes", []),
            )
        ),
        "effectiveMarketPhase": phase_view.get(
            "latestMarketPhase", item.get("marketPhase")
        ),
        "effectiveMarketPhaseReasonCodes": copy.deepcopy(
            phase_view.get(
                "latestMarketPhaseReasonCodes",
                item.get("marketPhaseReasonCodes", []),
            )
        ),
        "phaseConfirmationCount": int(item.get("phaseConfirmationCount") or 0),
    }


def _legacy_snapshot_prediction(record):
    features = record.get("features") if isinstance(record.get("features"), dict) else {}
    return {
        "legacyScore": record.get("legacyScore"),
        "scores": copy.deepcopy(record.get("scores", {})),
        "scoreVersion": features.get("scoreVersion"),
        "decisionScoreVersion": features.get("decisionScoreVersion"),
        # Version 1.0 mixed sources. Prefer the raw values retained in features.
        "opportunityType": features.get(
            "opportunityType", record.get("opportunityType")
        ),
        "opportunityTags": copy.deepcopy(features.get("opportunityTags", [])),
        "opportunityReasonCodes": copy.deepcopy(
            features.get("opportunityReasonCodes", [])
        ),
        "classificationQuality": features.get("classificationQuality"),
        "opportunityClassificationVersion": features.get(
            "opportunityClassificationVersion"
        ),
        "marketPhaseCandidate": features.get(
            "marketPhaseCandidate", record.get("marketPhaseCandidate")
        ),
        "marketPhaseReasonCodes": copy.deepcopy(
            features.get("marketPhaseReasonCodes", [])
        ),
        "marketPhaseVersion": features.get("marketPhaseVersion"),
        "dataQuality": features.get("dataQuality"),
    }


def _legacy_snapshot_lifecycle_context(record):
    features = record.get("features") if isinstance(record.get("features"), dict) else {}
    return {
        "signalEvent": record.get("signalEvent"),
        "effectiveOpportunityType": record.get("opportunityType"),
        "effectiveOpportunityTags": [],
        "effectiveOpportunityReasonCodes": [],
        "effectiveMarketPhase": record.get("marketPhase"),
        "effectiveMarketPhaseReasonCodes": [],
        "phaseConfirmationCount": int(features.get("phaseConfirmationCount") or 0),
    }


def validate_snapshot_outcome_version(version):
    value = str(version)
    if value not in SUPPORTED_SNAPSHOT_OUTCOME_VERSIONS:
        supported = ", ".join(sorted(SUPPORTED_SNAPSHOT_OUTCOME_VERSIONS))
        raise RuntimeError(
            f"Desteklenmeyen snapshot outcome contract version: {value}. "
            f"Desteklenen sürümler: {supported}."
        )
    return value


def resolve_run_snapshot_outcome_version(previous_metadata=None, resume=False):
    if not resume:
        return validate_snapshot_outcome_version(SNAPSHOT_OUTCOME_VERSION)
    metadata = previous_metadata if isinstance(previous_metadata, dict) else {}
    model_metadata = metadata.get("modelMetadata")
    if not isinstance(model_metadata, dict):
        raise RuntimeError(
            "Resume run metadata modelMetadata.snapshotOutcomeVersion içermiyor."
        )
    version = model_metadata.get("snapshotOutcomeVersion")
    if version is None:
        raise RuntimeError(
            "Resume run metadata snapshotOutcomeVersion içermiyor."
        )
    return validate_snapshot_outcome_version(version)


def _legacy_v1_stateful_features(item):
    return {
        field: copy.deepcopy(item.get(field))
        for field in SNAPSHOT_OUTCOME_V1_STATEFUL_FEATURE_FIELDS
        if field in item
    }


def _legacy_v1_features(item):
    return {
        field: copy.deepcopy(item.get(field))
        for field in SNAPSHOT_OUTCOME_V1_FEATURE_FIELDS
    }


def normalize_snapshot_outcome_record(record):
    """Normalize v1.0 snapshot rows in memory without rewriting their file."""
    normalized = copy.deepcopy(record)
    source_version = validate_snapshot_outcome_version(
        normalized.get("snapshotOutcomeVersion") or SNAPSHOT_OUTCOME_LEGACY_VERSION
    )
    raw_features = normalized.get("features")
    raw_features = raw_features if isinstance(raw_features, dict) else {}
    if source_version == SNAPSHOT_OUTCOME_LEGACY_VERSION:
        legacy_features = normalized.get("_legacyV1Features")
        normalized["_legacyV1Features"] = (
            copy.deepcopy(legacy_features)
            if isinstance(legacy_features, dict)
            else copy.deepcopy(raw_features)
        )
        legacy_state = normalized.get("_legacyV1StatefulFeatures")
        legacy_state = copy.deepcopy(legacy_state) \
            if isinstance(legacy_state, dict) else {}
        legacy_state.update({
            field: copy.deepcopy(raw_features.get(field))
            for field in SNAPSHOT_OUTCOME_V1_STATEFUL_FEATURE_FIELDS
            if field in raw_features
        })
        normalized["_legacyV1StatefulFeatures"] = legacy_state
    if not isinstance(normalized.get("prediction"), dict):
        normalized["prediction"] = _legacy_snapshot_prediction(normalized)
    if not isinstance(normalized.get("lifecycleContext"), dict):
        normalized["lifecycleContext"] = _legacy_snapshot_lifecycle_context(normalized)
    normalized["features"] = {
        field: copy.deepcopy(raw_features.get(field))
        for field in SNAPSHOT_OUTCOME_FEATURE_FIELDS
    }
    prediction = normalized["prediction"]
    lifecycle_context = normalized["lifecycleContext"]
    # Keep top-level fields backward compatible, but make their source unambiguous.
    normalized["legacyScore"] = prediction.get("legacyScore")
    normalized["scores"] = copy.deepcopy(prediction.get("scores", {}))
    normalized["opportunityType"] = prediction.get("opportunityType")
    normalized["marketPhaseCandidate"] = prediction.get("marketPhaseCandidate")
    normalized["marketPhase"] = lifecycle_context.get("effectiveMarketPhase")
    normalized["signalEvent"] = lifecycle_context.get("signalEvent")
    if source_version != SNAPSHOT_OUTCOME_VERSION:
        normalized["sourceSnapshotOutcomeVersion"] = source_version
        normalized["normalizedSnapshotOutcomeVersion"] = SNAPSHOT_OUTCOME_VERSION
    return normalized


def build_snapshot_outcome_record(item, effective_time_ms, *, lifecycle_id=None,
                                  signal_event=None, feature_source=None,
                                  model_metadata_ref=None,
                                  snapshot_outcome_version=SNAPSHOT_OUTCOME_VERSION):
    snapshot_outcome_version = validate_snapshot_outcome_version(
        snapshot_outcome_version
    )
    reference_price = item.get("analysisPrice")
    if not isinstance(reference_price, (int, float)) or reference_price <= 0:
        raise ValueError("Snapshot analysisPrice sıfır veya negatif olamaz.")
    effective_time_ms = int(effective_time_ms)
    contract = create_outcome_contract(effective_time_ms - 1)
    metadata_ref = copy.deepcopy(
        model_metadata_ref
        or build_model_metadata_ref(
            snapshot_outcome_version=snapshot_outcome_version
        )
    )
    metadata_ref_version = metadata_ref.get("snapshotOutcomeVersion")
    if metadata_ref_version is None:
        metadata_ref["snapshotOutcomeVersion"] = snapshot_outcome_version
    elif str(metadata_ref_version) != snapshot_outcome_version:
        raise RuntimeError(
            "Snapshot builder contract version ile modelMetadataRef sürümü uyuşmuyor."
        )
    raw_source = feature_source or item
    prediction = build_snapshot_prediction(raw_source)
    lifecycle_context = build_snapshot_lifecycle_context(item, signal_event)
    record = {
        "snapshotId": build_snapshot_id(
            item["symbol"], effective_time_ms, metadata_ref.get("modelVersion")
        ),
        "snapshotOutcomeVersion": snapshot_outcome_version,
        "modelMetadataRef": metadata_ref,
        "lifecycleId": lifecycle_id or item.get("signalId"),
        "symbol": item["symbol"],
        "effectiveTimeMs": effective_time_ms,
        "effectiveTimeUtc": datetime.fromtimestamp(
            effective_time_ms / 1000, timezone.utc
        ).isoformat(timespec="seconds"),
        "signalEvent": lifecycle_context["signalEvent"],
        "marketPhase": lifecycle_context["effectiveMarketPhase"],
        "marketPhaseCandidate": prediction["marketPhaseCandidate"],
        "opportunityType": prediction["opportunityType"],
        "legacyScore": prediction["legacyScore"],
        "scores": copy.deepcopy(prediction["scores"]),
        "prediction": prediction,
        "lifecycleContext": lifecycle_context,
        "referencePrice": float(reference_price),
        "referencePriceBasis": SNAPSHOT_REFERENCE_PRICE_BASIS,
        "features": snapshot_outcome_features(raw_source),
        "signalDirection": item.get("signalDirection", LONG),
        "tradingDay": snapshot_trading_day(effective_time_ms),
        "tradingDayBasis": SNAPSHOT_TRADING_DAY_BASIS,
        "snapshotSequenceInLifecycle": 0,
        "lifecycleSnapshotCount": 0,
        "outcomes": contract["outcomes"],
        "excursions": contract["excursions"],
        "outcomeSummary": contract["outcomeSummary"],
        "signalTimeMs": contract["signalTimeMs"],
        "signalTimeUtc": contract["signalTimeUtc"],
        "outcomeTrackingStatus": OUTCOME_PENDING,
    }
    if snapshot_outcome_version == SNAPSHOT_OUTCOME_LEGACY_VERSION:
        record["_legacyV1Features"] = _legacy_v1_features(raw_source)
        record["_legacyV1StatefulFeatures"] = _legacy_v1_stateful_features(
            raw_source
        )
    if item.get("rawEvaluation") is not None:
        record["rawEvaluation"] = copy.deepcopy(item["rawEvaluation"])
    return record

def _preserve_snapshot_outcome_evaluation(target, existing):
    if not existing:
        return target
    for field in (
        "outcomes", "excursions", "outcomeSummary", "outcomeTrackingStatus",
        "historicalOutcomeDataUnavailable",
    ):
        if field in existing:
            target[field] = copy.deepcopy(existing[field])
    return target


def finalize_snapshot_dependency_fields(records):
    counts = {}
    for record in records:
        lifecycle_id = record.get("lifecycleId")
        counts[lifecycle_id] = counts.get(lifecycle_id, 0) + 1
    sequence = {}
    for record in sorted(
        records, key=lambda row: (
            int(row.get("effectiveTimeMs", 0)), str(row.get("symbol", "")),
            str(row.get("snapshotId", "")),
        )
    ):
        lifecycle_id = record.get("lifecycleId")
        sequence[lifecycle_id] = sequence.get(lifecycle_id, 0) + 1
        record["snapshotSequenceInLifecycle"] = sequence[lifecycle_id]
        record["lifecycleSnapshotCount"] = counts[lifecycle_id]
    return records


def rebuild_snapshot_outcomes(timeline, existing_records=None, *,
                              snapshot_outcome_version=SNAPSHOT_OUTCOME_VERSION,
                              model_metadata_ref=None):
    snapshot_outcome_version = validate_snapshot_outcome_version(
        snapshot_outcome_version
    )
    existing_by_id = {
        record.get("snapshotId"): record
        for record in (existing_records or [])
        if record.get("snapshotId")
    }
    records_by_id = {}
    for row in sorted(timeline, key=lambda item: item["effectiveTimeUtc"]):
        if row.get("status") != "COMPLETED":
            continue
        effective_time_ms = int(
            datetime.fromisoformat(row["effectiveTimeUtc"]).timestamp() * 1000
        )
        lifecycle_by_symbol = {
            item.get("symbol"): item for item in row.get("lifecycleResults", [])
        }
        for raw_item in row.get("matchedResults", []):
            lifecycle_item = lifecycle_by_symbol.get(raw_item.get("symbol"))
            if lifecycle_item is None:
                continue
            record = build_snapshot_outcome_record(
                lifecycle_item,
                effective_time_ms,
                lifecycle_id=lifecycle_item.get("signalId"),
                signal_event=lifecycle_item.get("signalEvent"),
                feature_source=raw_item,
                model_metadata_ref=(
                    row.get("modelMetadataRef") or model_metadata_ref
                ),
                snapshot_outcome_version=snapshot_outcome_version,
            )
            record = _preserve_snapshot_outcome_evaluation(
                record, existing_by_id.get(record["snapshotId"])
            )
            records_by_id[record["snapshotId"]] = record
    records = sorted(
        records_by_id.values(),
        key=lambda row: (row["effectiveTimeMs"], row["symbol"], row["snapshotId"]),
    )
    return finalize_snapshot_dependency_fields(records)


def build_single_historical_snapshot_outcomes(results, analysis_context, signals):
    signals_by_symbol = {signal["symbol"]: signal for signal in signals}
    records = []
    for item in results:
        signal = signals_by_symbol.get(item["symbol"])
        records.append(build_snapshot_outcome_record(
            item,
            analysis_context.effective_time_ms,
            lifecycle_id=signal.get("signalId") if signal else None,
            signal_event=item.get("signalEvent", "HISTORICAL_SNAPSHOT"),
            feature_source=item,
            snapshot_outcome_version=SNAPSHOT_OUTCOME_VERSION,
        ))
    return finalize_snapshot_dependency_fields(records)


def read_snapshot_outcomes(path, *, payload_store=None, hydrate=True):
    path = Path(path)
    if not artifact_exists(path):
        return []
    records = []
    try:
        with open_artifact_text(path) as handle:
            for line in handle:
                if not line.strip():
                    continue
                value = json.loads(line)
                if payload_store is not None:
                    payload_store.validate_references(value)
                    if hydrate:
                        value = payload_store.hydrate_copy(value)
                records.append(
                    normalize_snapshot_outcome_record(value) if hydrate else value
                )
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"snapshot_outcomes.jsonl okunamadı: {error}") from error
    ids = [record.get("snapshotId") for record in records]
    if len(ids) != len(set(ids)):
        raise RuntimeError("snapshot_outcomes.jsonl duplicate snapshotId içeriyor.")
    return records


def serialize_snapshot_outcome_record(record, snapshot_outcome_version):
    snapshot_outcome_version = validate_snapshot_outcome_version(
        snapshot_outcome_version
    )
    normalized = normalize_snapshot_outcome_record(record)
    serialized = copy.deepcopy(normalized)
    serialized.pop("sourceSnapshotOutcomeVersion", None)
    serialized.pop("normalizedSnapshotOutcomeVersion", None)
    legacy_features = serialized.pop("_legacyV1Features", None)
    legacy_state = serialized.pop("_legacyV1StatefulFeatures", {})
    serialized["snapshotOutcomeVersion"] = snapshot_outcome_version
    metadata_ref = serialized.get("modelMetadataRef")
    if not isinstance(metadata_ref, dict):
        raise RuntimeError("Snapshot record modelMetadataRef içermiyor.")
    metadata_ref = copy.deepcopy(metadata_ref)
    metadata_ref["snapshotOutcomeVersion"] = snapshot_outcome_version
    serialized["modelMetadataRef"] = metadata_ref
    if snapshot_outcome_version == SNAPSHOT_OUTCOME_VERSION:
        return serialized

    prediction = normalized["prediction"]
    lifecycle_context = normalized["lifecycleContext"]
    serialized.pop("prediction", None)
    serialized.pop("lifecycleContext", None)
    serialized.pop("marketPhaseCandidate", None)
    serialized["signalEvent"] = lifecycle_context.get("signalEvent")
    serialized["opportunityType"] = lifecycle_context.get(
        "effectiveOpportunityType"
    )
    serialized["marketPhase"] = lifecycle_context.get("effectiveMarketPhase")
    serialized["legacyScore"] = prediction.get("legacyScore")
    serialized["scores"] = copy.deepcopy(prediction.get("scores", {}))
    legacy_features = copy.deepcopy(legacy_features) \
        if isinstance(legacy_features, dict) else _legacy_v1_features({})
    serialized["features"] = legacy_features
    return serialized


def validate_snapshot_outcome_contract(records, *, run_metadata=None,
                                       snapshot_outcome_version=None):
    expected_version = snapshot_outcome_version
    if run_metadata is not None:
        model_metadata = run_metadata.get("modelMetadata") \
            if isinstance(run_metadata, dict) else None
        if not isinstance(model_metadata, dict):
            raise RuntimeError("Run metadata modelMetadata içermiyor.")
        run_version = model_metadata.get("snapshotOutcomeVersion")
        if run_version is None:
            raise RuntimeError("Run metadata snapshotOutcomeVersion içermiyor.")
        run_version = validate_snapshot_outcome_version(run_version)
        if expected_version is not None and str(expected_version) != run_version:
            raise RuntimeError(
                "Checkpoint contract version ile run metadata sürümü uyuşmuyor."
            )
        expected_version = run_version
    expected_version = validate_snapshot_outcome_version(
        expected_version or SNAPSHOT_OUTCOME_VERSION
    )
    for record in records:
        record_version = validate_snapshot_outcome_version(
            record.get("snapshotOutcomeVersion")
        )
        metadata_ref = record.get("modelMetadataRef")
        if not isinstance(metadata_ref, dict):
            raise RuntimeError("Snapshot record modelMetadataRef içermiyor.")
        reference_version = validate_snapshot_outcome_version(
            metadata_ref.get("snapshotOutcomeVersion")
        )
        if record_version != reference_version:
            raise RuntimeError(
                "Snapshot record version ile modelMetadataRef sürümü uyuşmuyor."
            )
        if record_version != expected_version:
            raise RuntimeError(
                "Snapshot record version ile run contract sürümü uyuşmuyor."
            )
    return expected_version


def snapshot_outcome_serializable_records(records, snapshot_outcome_version):
    return [
        serialize_snapshot_outcome_record(record, snapshot_outcome_version)
        for record in sorted(
            records,
            key=lambda row: (
                row["effectiveTimeMs"], row["symbol"], row["snapshotId"]
            ),
        )
    ]


def snapshot_outcome_records_changed(before, after, snapshot_outcome_version):
    return snapshot_outcome_serializable_records(
        before, snapshot_outcome_version
    ) != snapshot_outcome_serializable_records(
        after, snapshot_outcome_version
    )


def write_snapshot_outcome_checkpoint(run_dir, records, *, run_metadata=None,
                                      snapshot_outcome_version=None,
                                      payload_store=None,
                                      checkpoint_payload_manifest=True):
    snapshot_outcome_version = validate_snapshot_outcome_contract(
        records,
        run_metadata=run_metadata,
        snapshot_outcome_version=snapshot_outcome_version,
    )
    ordered = sorted(
        records,
        key=lambda row: (
            row["effectiveTimeMs"], row["symbol"], row["snapshotId"]
        ),
    )
    def chunks():
        for record in ordered:
            row = serialize_snapshot_outcome_record(
                record, snapshot_outcome_version
            )
            if payload_store is not None:
                row = payload_store.compact_copy(row)
            yield json.dumps(row, ensure_ascii=False) + "\n"

    write_text_atomic_chunks(
        run_dir / "snapshot_outcomes.jsonl",
        chunks(),
    )
    if payload_store is not None and checkpoint_payload_manifest:
        payload_store.checkpoint_manifest()


def snapshot_outcome_summary(records, snapshot_outcome_version=None):
    if snapshot_outcome_version is None:
        versions = {
            str(record.get("snapshotOutcomeVersion"))
            for record in records if record.get("snapshotOutcomeVersion") is not None
        }
        if len(versions) > 1:
            raise RuntimeError("Snapshot summary karışık contract version içeriyor.")
        snapshot_outcome_version = (
            next(iter(versions)) if versions else SNAPSHOT_OUTCOME_VERSION
        )
    snapshot_outcome_version = validate_snapshot_outcome_version(
        snapshot_outcome_version
    )
    base = historical_outcome_summary(records)
    base["snapshotCount"] = base.pop("signalCount")
    base["completedSnapshotCount"] = base.pop("completedSignalCount")
    base["pendingSnapshotCount"] = base.pop("pendingSignalCount")
    base["uniqueLifecycleCount"] = len({
        record.get("lifecycleId") for record in records if record.get("lifecycleId")
    })
    base["uniqueSymbolCount"] = len({record.get("symbol") for record in records})
    base["uniqueTradingDayCount"] = len({record.get("tradingDay") for record in records})
    base["snapshotOutcomeVersion"] = snapshot_outcome_version
    return base


@contextmanager
def evaluation_candle_cache_scope(cache=None):
    """Share completed 15m candles across outcome and TP/SL evaluators."""
    global ACTIVE_EVALUATION_CANDLE_CACHE
    previous = ACTIVE_EVALUATION_CANDLE_CACHE
    ACTIVE_EVALUATION_CANDLE_CACHE = (
        cache if cache is not None else ThreadSafeEvaluationCandleCache()
    )
    try:
        yield ACTIVE_EVALUATION_CANDLE_CACHE
    finally:
        ACTIVE_EVALUATION_CANDLE_CACHE = previous


def get_evaluation_candles(symbol, start_time_ms, end_time_ms, server_time_ms):
    start_time_ms = int(start_time_ms)
    end_time_ms = min(int(end_time_ms), int(server_time_ms))
    if end_time_ms < start_time_ms:
        return []
    cache = ACTIVE_EVALUATION_CANDLE_CACHE

    def read_cached():
        if isinstance(cache, ThreadSafeEvaluationCandleCache):
            return cache.get(symbol)
        return cache.get(symbol) if isinstance(cache, dict) else None

    def write_cached(value):
        if isinstance(cache, ThreadSafeEvaluationCandleCache):
            cache.set(symbol, value)
        elif isinstance(cache, dict):
            cache[symbol] = copy.deepcopy(value)

    symbol_lock = (
        cache.symbol_lock(symbol)
        if isinstance(cache, ThreadSafeEvaluationCandleCache)
        else nullcontext()
    )
    with symbol_lock:
        cached = read_cached()
        if isinstance(cached, dict):
            cached_start = int(cached.get("startTimeMs", 0))
            cached_end = int(cached.get("endTimeMs", -1))
            if cached_start <= start_time_ms and cached_end >= end_time_ms:
                return [
                    candle for candle in cached.get("candles", [])
                    if int(candle[0]) >= start_time_ms
                    and int(candle[6]) + 1 <= end_time_ms
                ]
            fetch_start = min(start_time_ms, cached_start)
            fetch_end = max(end_time_ms, cached_end)
        else:
            fetch_start, fetch_end = start_time_ms, end_time_ms
        candles = get_outcome_klines_paginated(symbol, fetch_start, fetch_end)
        completed = [
            candle for candle in candles
            if int(candle[0]) >= fetch_start
            and int(candle[6]) + 1 <= min(fetch_end, int(server_time_ms))
        ]
        write_cached({
            "startTimeMs": fetch_start,
            "endTimeMs": min(fetch_end, int(server_time_ms)),
            "candles": copy.deepcopy(completed),
        })
        return [
            candle for candle in completed
            if int(candle[0]) >= start_time_ms
            and int(candle[6]) + 1 <= end_time_ms
        ]


def _evaluate_outcome_symbol(symbol, tagged_records, server_time_ms, evaluated_at):
    ready = [
        (set_name, record_index, record)
        for set_name, record_index, record in tagged_records
        if any(
            due_time <= server_time_ms
            for due_time in pending_outcome_due_times(record)
        )
    ]
    if not ready:
        return symbol, set(), None, tagged_records
    start_time_ms = min(record["signalTimeMs"] for _, _, record in ready)
    due_times = [
        due_time for _, _, record in ready
        for due_time in pending_outcome_due_times(record)
        if due_time <= server_time_ms
    ]
    if not due_times:
        return symbol, set(), None, tagged_records
    end_time_ms = max(due_times)
    try:
        with request_stage_scope("OUTCOME_EVALUATION"):
            candles = get_evaluation_candles(
                symbol, start_time_ms, end_time_ms, server_time_ms
            )
    except QuotaEmergencyError:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        failed_sets = set()
        for set_name, _, record in ready:
            record["historicalOutcomeDataUnavailable"] = True
            failed_sets.add(set_name)
        return symbol, failed_sets, str(error), tagged_records
    candles_by_due_time = {
        int(candle[6]) + 1: candle for candle in candles
        if int(candle[0]) >= start_time_ms
        and int(candle[6]) + 1 <= server_time_ms
    }
    for _, _, record in ready:
        evaluate_outcome_fields(
            record, candles_by_due_time, server_time_ms, evaluated_at
        )
    return symbol, set(), None, tagged_records


def evaluate_outcome_record_sets(record_sets, server_time_ms, max_workers=1):
    # Workers operate on copies. Mutations are applied in deterministic symbol
    # order on the caller thread so parallel completion order cannot affect JSON.
    records_by_symbol = {}
    for set_name, records in record_sets.items():
        for record_index, record in enumerate(records):
            records_by_symbol.setdefault(record["symbol"], []).append(
                (set_name, record_index, copy.deepcopy(record))
            )
    evaluated_at = datetime.fromtimestamp(
        server_time_ms / 1000, timezone.utc
    ).isoformat(timespec="seconds")
    failed_symbols = {set_name: set() for set_name in record_sets}
    symbols = sorted(records_by_symbol)
    max_workers = max(1, min(int(max_workers), max(1, len(symbols))))
    if max_workers == 1:
        completed = [
            _evaluate_outcome_symbol(
                symbol, records_by_symbol[symbol], server_time_ms, evaluated_at
            )
            for symbol in symbols
        ]
    else:
        completed = []
        with controlled_thread_pool(max_workers, "outcome-symbol") as executor:
            futures = {
                executor.submit(
                    _evaluate_outcome_symbol, symbol, records_by_symbol[symbol],
                    server_time_ms, evaluated_at,
                ): symbol
                for symbol in symbols
            }
            for future in as_completed(futures):
                completed.append(future.result())
    for symbol, failed_sets, _, updated_records in sorted(
        completed, key=lambda item: item[0]
    ):
        for set_name, record_index, updated in updated_records:
            original = record_sets[set_name][record_index]
            original.clear()
            original.update(updated)
        for set_name in failed_sets:
            failed_symbols[set_name].add(symbol)
    return failed_symbols


def historical_outcome_summary(signals):
    horizon_stats = {}
    summary = {"signalCount": len(signals)}
    for horizon in OUTCOME_HORIZONS_MINUTES:
        evaluated = [signal["outcomes"][horizon] for signal in signals
                     if signal["outcomes"][horizon]["status"] == OUTCOME_EVALUATED]
        positive = sum(outcome["isPositive"] is True for outcome in evaluated)
        stats = {
            "evaluatedCount": len(evaluated), "positiveCount": positive,
            "negativeOrFlatCount": len(evaluated) - positive,
            "positiveRatePct": positive / len(evaluated) * 100 if evaluated else None,
        }
        horizon_stats[horizon] = stats
        suffix = horizon
        summary[f"evaluated{suffix}"] = stats["evaluatedCount"]
        summary[f"positive{suffix}"] = stats["positiveCount"]
    summary["horizons"] = horizon_stats
    summary["evaluatedHorizonCount"] = sum(stats["evaluatedCount"] for stats in horizon_stats.values())
    summary["completedSignalCount"] = sum(signal["outcomeTrackingStatus"] == "COMPLETED" for signal in signals)
    summary["pendingSignalCount"] = sum(signal["outcomeTrackingStatus"] == OUTCOME_PENDING for signal in signals)
    summary["failedSymbolCount"] = 0
    return summary


@contextmanager
def snapshot_outcome_evaluation_scope(records):
    global ACTIVE_SNAPSHOT_OUTCOME_RECORDS
    previous = ACTIVE_SNAPSHOT_OUTCOME_RECORDS
    ACTIVE_SNAPSHOT_OUTCOME_RECORDS = records
    try:
        yield
    finally:
        ACTIVE_SNAPSHOT_OUTCOME_RECORDS = previous


def evaluate_historical_outcomes(signals, server_time_ms, max_workers=1):
    record_sets = {"lifecycle": signals}
    if ACTIVE_SNAPSHOT_OUTCOME_RECORDS is not None:
        record_sets["snapshot"] = ACTIVE_SNAPSHOT_OUTCOME_RECORDS
    failed = evaluate_outcome_record_sets(record_sets, server_time_ms, max_workers=max_workers)
    summary = historical_outcome_summary(signals)
    summary["failedSymbolCount"] = len(failed["lifecycle"])
    return summary


def evaluate_snapshot_outcomes(records, server_time_ms, max_workers=1):
    failed = evaluate_outcome_record_sets({"snapshot": records}, server_time_ms, max_workers=max_workers)
    summary = snapshot_outcome_summary(records)
    summary["failedSymbolCount"] = len(failed["snapshot"])
    return summary




def validate_tp_sl_simulation_version(version):
    value = str(version)
    if value != TP_SL_SIMULATION_VERSION:
        raise RuntimeError(
            f"Desteklenmeyen TP/SL simulation version: {value}. "
            f"Desteklenen sürüm: {TP_SL_SIMULATION_VERSION}."
        )
    return value


def tp_sl_source_record(source, universe):
    if universe == TP_SL_UNIVERSE_LIFECYCLE:
        initial = source.get("initialSnapshot")
        initial = initial if isinstance(initial, dict) else {}
        return {
            "sourceId": source.get("signalId"),
            "lifecycleId": source.get("signalId"),
            "symbol": source.get("symbol"),
            "signalDirection": source.get("signalDirection", LONG),
            "signalTimeMs": source.get("signalTimeMs"),
            "signalTimeUtc": source.get("signalTimeUtc"),
            "referencePrice": source.get("signalPrice"),
            "referencePriceBasis": "INITIAL_LIFECYCLE_SIGNAL_PRICE",
            "sourceAtr14_1h": initial.get("atr14_1h", initial.get("smaAtr14_1h")),
            "sourceAtrBasis": "INITIAL_SNAPSHOT_ATR14_1H",
            "sourceModelMetadataRef": copy.deepcopy(
                initial.get("modelMetadataRef", {})
            ),
        }
    if universe == TP_SL_UNIVERSE_SNAPSHOT:
        features = source.get("features")
        features = features if isinstance(features, dict) else {}
        return {
            "sourceId": source.get("snapshotId"),
            "lifecycleId": source.get("lifecycleId"),
            "symbol": source.get("symbol"),
            "signalDirection": source.get("signalDirection", LONG),
            "signalTimeMs": source.get("signalTimeMs"),
            "signalTimeUtc": source.get("signalTimeUtc"),
            "referencePrice": source.get("referencePrice"),
            "referencePriceBasis": source.get(
                "referencePriceBasis", SNAPSHOT_REFERENCE_PRICE_BASIS
            ),
            "sourceAtr14_1h": features.get("atr14_1h", features.get("smaAtr14_1h")),
            "sourceAtrBasis": "SNAPSHOT_ATR14_1H",
            "sourceModelMetadataRef": copy.deepcopy(
                source.get("modelMetadataRef", {})
            ),
        }
    raise ValueError(f"Geçersiz TP/SL simulation universe: {universe}")


def tp_sl_scenario_config_hash(scenario):
    canonical = json.dumps(
        scenario, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_tp_sl_simulation_id(universe, source_id, entry_model, scenario_id,
                              policy, scenario_config_hash=None):
    if universe not in TP_SL_UNIVERSES:
        raise ValueError(f"Geçersiz TP/SL simulation universe: {universe}")
    if not source_id:
        raise ValueError("TP/SL simulation sourceId zorunludur.")
    scenario_token = str(scenario_config_hash or "UNVERSIONED")[:16]
    return (
        f"{TP_SL_SIMULATION_VERSION}:{universe}:{source_id}:"
        f"{entry_model}:{scenario_id}:{scenario_token}:{policy}"
    )


def build_tp_sl_simulation_record(source, universe, entry_model, scenario,
                                  ambiguous_policy, model_metadata_ref=None):
    source_view = tp_sl_source_record(source, universe)
    if not source_view.get("sourceId") or not source_view.get("symbol"):
        raise ValueError("TP/SL simulation source kimliği veya sembolü eksik.")
    signal_time_ms = source_view.get("signalTimeMs")
    reference_price = source_view.get("referencePrice")
    if not isinstance(signal_time_ms, int):
        raise ValueError("TP/SL simulation signalTimeMs integer olmalıdır.")
    if not isinstance(reference_price, (int, float)) or reference_price <= 0:
        raise ValueError("TP/SL simulation referencePrice pozitif olmalıdır.")
    if entry_model not in TP_SL_ENTRY_MODELS:
        raise ValueError(f"Geçersiz TP/SL entry model: {entry_model}")
    if ambiguous_policy not in TP_SL_AMBIGUOUS_POLICIES:
        raise ValueError(f"Geçersiz TP/SL ambiguity policy: {ambiguous_policy}")
    scenario_copy = copy.deepcopy(scenario)
    scenario_id = scenario_copy.get("scenarioId")
    if not scenario_id:
        raise ValueError("TP/SL scenarioId zorunludur.")
    scenario_config_hash = tp_sl_scenario_config_hash(scenario_copy)
    metadata_ref = copy.deepcopy(
        model_metadata_ref or source_view.get("sourceModelMetadataRef")
        or build_model_metadata_ref()
    )
    metadata_ref["tpSlSimulationVersion"] = TP_SL_SIMULATION_VERSION
    atr_value = source_view.get("sourceAtr14_1h")
    return {
        "simulationId": build_tp_sl_simulation_id(
            universe, source_view["sourceId"], entry_model, scenario_id,
            ambiguous_policy, scenario_config_hash,
        ),
        "tpSlSimulationVersion": TP_SL_SIMULATION_VERSION,
        "entryModelVersion": TP_SL_ENTRY_MODEL_VERSION,
        "costModelVersion": TP_SL_COST_MODEL_VERSION,
        "modelMetadataRef": metadata_ref,
        "universe": universe,
        "sourceId": source_view["sourceId"],
        "lifecycleId": source_view.get("lifecycleId"),
        "symbol": source_view["symbol"],
        "signalDirection": source_view["signalDirection"],
        "signalTimeMs": signal_time_ms,
        "signalTimeUtc": source_view.get("signalTimeUtc"),
        "referencePrice": float(reference_price),
        "referencePriceBasis": source_view["referencePriceBasis"],
        "sourceAtr14_1h": (
            float(atr_value) if isinstance(atr_value, (int, float)) else None
        ),
        "sourceAtrBasis": source_view["sourceAtrBasis"],
        "entryModel": entry_model,
        "entryModelIdealized": entry_model == ENTRY_SIGNAL_CLOSE,
        "scenarioId": scenario_id,
        "scenarioConfigHash": scenario_config_hash,
        "scenario": scenario_copy,
        "ambiguousPolicy": ambiguous_policy,
        "isDefaultAmbiguousPolicy": (
            ambiguous_policy == TP_SL_DEFAULT_AMBIGUOUS_POLICY
        ),
        "simulationStatus": SIMULATION_PENDING,
        "entryPrice": None,
        "entryTimeMs": None,
        "takeProfitPrice": None,
        "stopLossPrice": None,
        "rawExitType": None,
        "resolvedExitType": None,
        "exitType": None,
        "exitPrice": None,
        "exitTimeMs": None,
        "holdingMinutes": None,
        "returnPct": None,
        "isPositive": None,
        "ambiguousBothHit": False,
        "excludedFromStatistics": False,
        "dataUnavailableReason": None,
        "evaluationAttemptCount": 0,
        "lastEvaluationAttemptAt": None,
        "lastEvaluationError": None,
        "evaluatedAt": None,
        "resultBasis": TP_SL_RESULT_BASIS,
        "feesIncluded": False,
        "slippageIncluded": False,
        "fundingCostIncluded": False,
    }


def _preserve_tp_sl_evaluation(target, existing):
    if not isinstance(existing, dict):
        return target
    if existing.get("simulationStatus") not in {
        SIMULATION_EVALUATED, SIMULATION_DATA_UNAVAILABLE,
    }:
        return target
    immutable = {
        "simulationId", "universe", "sourceId", "lifecycleId", "symbol",
        "signalDirection", "signalTimeMs", "referencePrice", "entryModel",
        "scenarioId", "scenarioConfigHash", "ambiguousPolicy",
    }
    if any(target.get(field) != existing.get(field) for field in immutable):
        raise RuntimeError("TP/SL existing simulation immutable alanları uyuşmuyor.")
    for field in (
        "simulationStatus", "direction", "entryPrice", "entryTimeMs",
        "entryModelIdealized", "entrySourceCandleOpenTime",
        "entrySourceCandleCloseTime", "takeProfitPrice", "stopLossPrice",
        "maxHoldingMinutes", "timeStopMinutes", "rawExitType",
        "resolvedExitType", "exitType", "exitPrice", "exitTimeMs",
        "holdingMinutes", "returnPct", "isPositive", "ambiguousBothHit",
        "excludedFromStatistics", "sourceCandleOpenTime",
        "sourceCandleCloseTime", "dataUnavailableReason",
        "evaluationAttemptCount", "lastEvaluationAttemptAt",
        "lastEvaluationError", "evaluatedAt", "resultBasis",
        "feesIncluded", "slippageIncluded", "fundingCostIncluded",
    ):
        if field in existing:
            target[field] = copy.deepcopy(existing[field])
    return target


def rebuild_tp_sl_simulations(sources, universe, existing_records=None,
                              model_metadata_ref=None):
    existing_by_id = {
        record.get("simulationId"): record for record in (existing_records or [])
        if record.get("simulationId")
    }
    records = []
    for source in sources:
        try:
            source_view = tp_sl_source_record(source, universe)
        except (TypeError, ValueError):
            continue
        if not source_view.get("sourceId") or not source_view.get("symbol"):
            continue
        if not isinstance(source_view.get("signalTimeMs"), int):
            continue
        if not isinstance(source_view.get("referencePrice"), (int, float)) \
                or source_view["referencePrice"] <= 0:
            continue
        for entry_model in TP_SL_ENTRY_MODELS:
            for scenario in scenario_matrix():
                for policy in TP_SL_AMBIGUOUS_POLICIES:
                    record = build_tp_sl_simulation_record(
                        source, universe, entry_model, scenario, policy,
                        model_metadata_ref,
                    )
                    records.append(_preserve_tp_sl_evaluation(
                        record, existing_by_id.get(record["simulationId"])
                    ))
    return sorted(records, key=lambda row: (
        row["signalTimeMs"], row["symbol"], row["simulationId"]
    ))


def read_tp_sl_simulations(path, *, payload_store=None, hydrate=True):
    path = Path(path)
    if not artifact_exists(path):
        return []
    try:
        with open_artifact_text(path) as handle:
            records = [json.loads(line) for line in handle if line.strip()]
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"{path.name} okunamadı: {error}") from error
    if payload_store is not None:
        for record in records:
            payload_store.validate_references(record)
        if hydrate:
            records = [payload_store.hydrate_copy(record) for record in records]
    ids = [record.get("simulationId") for record in records]
    if len(ids) != len(set(ids)):
        raise RuntimeError(f"{path.name} duplicate simulationId içeriyor.")
    for record in records:
        validate_tp_sl_simulation_version(record.get("tpSlSimulationVersion"))
        metadata_ref = record.get("modelMetadataRef")
        if not isinstance(metadata_ref, dict) or metadata_ref.get(
            "tpSlSimulationVersion"
        ) != TP_SL_SIMULATION_VERSION:
            raise RuntimeError(
                f"{path.name} modelMetadataRef TP/SL sürümü uyuşmuyor."
            )
        if record.get("scenarioConfigHash") != tp_sl_scenario_config_hash(
            record.get("scenario") or {}
        ):
            raise RuntimeError(f"{path.name} scenario config hash uyuşmuyor.")
    return records


def write_tp_sl_simulation_checkpoint(
    path, records, *, run_metadata=None, payload_store=None,
):
    ordered = sorted(records, key=lambda row: (
        row["signalTimeMs"], row["symbol"], row["simulationId"]
    ))
    simulation_ids = [record.get("simulationId") for record in ordered]
    if len(simulation_ids) != len(set(simulation_ids)):
        raise RuntimeError("TP/SL simulation checkpoint duplicate simulationId içeriyor.")
    run_config_hash = (run_metadata or {}).get("modelMetadata", {}).get(
        "configHash"
    )
    for record in ordered:
        if record.get("tpSlSimulationVersion") != TP_SL_SIMULATION_VERSION:
            raise RuntimeError("TP/SL simulation record version uyuşmuyor.")
        metadata_ref = record.get("modelMetadataRef")
        if not isinstance(metadata_ref, dict) or metadata_ref.get(
            "tpSlSimulationVersion"
        ) != TP_SL_SIMULATION_VERSION:
            raise RuntimeError("TP/SL simulation modelMetadataRef version uyuşmuyor.")
        if record.get("scenarioConfigHash") != tp_sl_scenario_config_hash(
            record.get("scenario") or {}
        ):
            raise RuntimeError("TP/SL scenario config hash uyuşmuyor.")
        if run_config_hash is not None and metadata_ref.get("configHash") != run_config_hash:
            raise RuntimeError("TP/SL simulation configHash run metadata ile uyuşmuyor.")
    def chunks():
        for record in ordered:
            durable = (
                payload_store.compact_copy(record)
                if payload_store is not None else record
            )
            yield json.dumps(durable, ensure_ascii=False) + "\n"

    write_text_atomic_chunks(
        path,
        chunks(),
    )


def _mark_tp_sl_data_unavailable(record, reason, evaluated_at):
    record.update({
        "simulationStatus": SIMULATION_DATA_UNAVAILABLE,
        "rawExitType": EXIT_DATA_UNAVAILABLE,
        "resolvedExitType": EXIT_DATA_UNAVAILABLE,
        "exitType": EXIT_DATA_UNAVAILABLE,
        "dataUnavailableReason": reason,
        "lastEvaluationError": None,
        "evaluatedAt": evaluated_at,
    })


def tp_sl_required_holding_minutes(record):
    scenario = record.get("scenario") or {}
    maximum = int(scenario["maxHoldingMinutes"])
    time_stop = scenario.get("timeStopMinutes")
    return min(maximum, int(time_stop)) if time_stop is not None else maximum


def evaluate_tp_sl_simulation_record(record, candles, server_time_ms,
                                     evaluated_at):
    if record.get("simulationStatus") != SIMULATION_PENDING:
        return
    record["evaluationAttemptCount"] = int(
        record.get("evaluationAttemptCount") or 0
    ) + 1
    record["lastEvaluationAttemptAt"] = evaluated_at
    record["lastEvaluationError"] = None
    entry = resolve_entry(
        candles,
        signal_time_ms=record["signalTimeMs"],
        signal_close_price=record["referencePrice"],
        entry_model=record["entryModel"],
    )
    if not entry["available"]:
        if server_time_ms < record["signalTimeMs"] + FIFTEEN_MINUTES_MS:
            return
        _mark_tp_sl_data_unavailable(
            record, entry.get("dataUnavailableReason")
            or "NEXT_CANDLE_OPEN_UNAVAILABLE", evaluated_at
        )
        return
    record.update({
        "entryPrice": entry["entryPrice"],
        "entryTimeMs": entry["entryTimeMs"],
        "entryModelIdealized": entry["entryModelIdealized"],
    })
    for field in ("entrySourceCandleOpenTime", "entrySourceCandleCloseTime"):
        if field in entry:
            record[field] = entry[field]
    scenario = record["scenario"]
    atr_value = record.get("sourceAtr14_1h")
    if scenario.get("basis") == SCENARIO_BASIS_ATR and (
        not isinstance(atr_value, (int, float)) or atr_value <= 0
    ):
        _mark_tp_sl_data_unavailable(
            record, "SNAPSHOT_ATR_UNAVAILABLE", evaluated_at
        )
        return
    try:
        take_profit, stop_loss = price_levels_for_scenario(
            entry["entryPrice"], record["signalDirection"], scenario,
            atr_value=atr_value,
        )
    except ValueError as error:
        _mark_tp_sl_data_unavailable(record, str(error), evaluated_at)
        return
    record["takeProfitPrice"] = take_profit
    record["stopLossPrice"] = stop_loss
    result = simulate_tp_sl(
        entry["candles"], record["signalDirection"], entry["entryPrice"],
        take_profit, stop_loss, int(scenario["maxHoldingMinutes"]),
        record["ambiguousPolicy"], entry_time_ms=entry["entryTimeMs"],
        time_stop_minutes=scenario.get("timeStopMinutes"),
    )
    required_due_time = (
        entry["entryTimeMs"]
        + tp_sl_required_holding_minutes(record) * 60_000
    )
    if result["rawExitType"] == EXIT_DATA_UNAVAILABLE:
        reason = result.get("dataUnavailableReason")
        if reason in {"ENTRY_CANDLE_MISSING", "CANDLE_GAP"}:
            _mark_tp_sl_data_unavailable(record, reason, evaluated_at)
            return
        if server_time_ms < required_due_time:
            return
        _mark_tp_sl_data_unavailable(
            record, reason or "INCOMPLETE_CANDLE_WINDOW", evaluated_at
        )
        return
    record.update(copy.deepcopy(result))
    record["simulationStatus"] = SIMULATION_EVALUATED
    record["evaluatedAt"] = evaluated_at
    record["dataUnavailableReason"] = None
    record["lastEvaluationError"] = None


def _evaluate_tp_sl_symbol(symbol, tagged_records, server_time_ms, evaluated_at):
    start_time_ms = min(record["signalTimeMs"] for _, _, record in tagged_records)
    end_time_ms = min(
        int(server_time_ms),
        max(
            record["signalTimeMs"]
            + tp_sl_required_holding_minutes(record) * 60_000
            for _, _, record in tagged_records
        ),
    )
    try:
        with request_stage_scope("TP_SL_EVALUATION"):
            candles = get_evaluation_candles(
                symbol, start_time_ms, end_time_ms, server_time_ms
            )
    except QuotaEmergencyError:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        failed_sets = set()
        for universe, _, record in tagged_records:
            record["evaluationAttemptCount"] = int(
                record.get("evaluationAttemptCount") or 0
            ) + 1
            record["lastEvaluationAttemptAt"] = evaluated_at
            record["lastEvaluationError"] = str(error)
            failed_sets.add(universe)
        return symbol, failed_sets, str(error), tagged_records
    for _, _, record in tagged_records:
        evaluate_tp_sl_simulation_record(
            record, candles, server_time_ms, evaluated_at
        )
    return symbol, set(), None, tagged_records


def evaluate_tp_sl_simulation_sets(record_sets, server_time_ms, max_workers=1):
    by_symbol = {}
    for universe, records in record_sets.items():
        for record_index, record in enumerate(records):
            if record.get("simulationStatus") != SIMULATION_PENDING:
                continue
            if server_time_ms < int(record["signalTimeMs"]) + FIFTEEN_MINUTES_MS:
                continue
            by_symbol.setdefault(record["symbol"], []).append(
                (universe, record_index, copy.deepcopy(record))
            )
    evaluated_at = datetime.fromtimestamp(
        server_time_ms / 1000, timezone.utc
    ).isoformat(timespec="seconds")
    failed_symbols = {universe: set() for universe in record_sets}
    symbols = sorted(by_symbol)
    max_workers = max(1, min(int(max_workers), max(1, len(symbols))))
    if max_workers == 1:
        completed = [
            _evaluate_tp_sl_symbol(
                symbol, by_symbol[symbol], server_time_ms, evaluated_at
            )
            for symbol in symbols
        ]
    else:
        completed = []
        with controlled_thread_pool(max_workers, "tp-sl-symbol") as executor:
            futures = {
                executor.submit(
                    _evaluate_tp_sl_symbol, symbol, by_symbol[symbol],
                    server_time_ms, evaluated_at,
                ): symbol
                for symbol in symbols
            }
            for future in as_completed(futures):
                completed.append(future.result())
    for symbol, failed_sets, _, updated_records in sorted(
        completed, key=lambda item: item[0]
    ):
        for universe, record_index, updated in updated_records:
            original = record_sets[universe][record_index]
            original.clear()
            original.update(updated)
        for universe in failed_sets:
            failed_symbols[universe].add(symbol)
    return failed_symbols


def tp_sl_universe_summary(records):
    evaluated = [
        record for record in records
        if record.get("simulationStatus") == SIMULATION_EVALUATED
    ]
    unavailable = [
        record for record in records
        if record.get("simulationStatus") == SIMULATION_DATA_UNAVAILABLE
    ]
    pending = [
        record for record in records
        if record.get("simulationStatus") == SIMULATION_PENDING
    ]
    included_returns = [
        record["returnPct"] for record in evaluated
        if not record.get("excludedFromStatistics")
        and isinstance(record.get("returnPct"), (int, float))
    ]
    exit_types = {}
    for record in evaluated:
        key = record.get("resolvedExitType") or record.get("rawExitType")
        exit_types[key] = exit_types.get(key, 0) + 1
    return {
        "sourceCount": len({record.get("sourceId") for record in records}),
        "simulationCount": len(records),
        "evaluatedCount": len(evaluated),
        "pendingCount": len(pending),
        "dataUnavailableCount": len(unavailable),
        "ambiguousCount": sum(
            record.get("ambiguousBothHit") is True for record in evaluated
        ),
        "excludedCount": sum(
            record.get("excludedFromStatistics") is True for record in evaluated
        ),
        "positiveCount": sum(value > 0 for value in included_returns),
        "negativeOrFlatCount": sum(value <= 0 for value in included_returns),
        "averageReturnPct": (
            statistics.mean(included_returns) if included_returns else None
        ),
        "medianReturnPct": (
            statistics.median(included_returns) if included_returns else None
        ),
        "exitTypeCounts": exit_types,
    }


def tp_sl_simulation_summary(lifecycle_records, snapshot_records):
    return {
        "tpSlSimulationVersion": TP_SL_SIMULATION_VERSION,
        "entryModelVersion": TP_SL_ENTRY_MODEL_VERSION,
        "costModelVersion": TP_SL_COST_MODEL_VERSION,
        "resultBasis": TP_SL_RESULT_BASIS,
        "feesIncluded": False,
        "slippageIncluded": False,
        "fundingCostIncluded": False,
        "lifecycle": tp_sl_universe_summary(lifecycle_records),
        "snapshot": tp_sl_universe_summary(snapshot_records),
    }


def write_tp_sl_simulation_artifacts(run_dir, lifecycle_records,
                                     snapshot_records, summary_data=None,
                                     run_metadata=None, payload_store=None,
                                     checkpoint_payload_manifest=True):
    metadata_version = (run_metadata or {}).get("modelMetadata", {}).get(
        "tpSlSimulationVersion"
    )
    if metadata_version is not None and str(metadata_version) != TP_SL_SIMULATION_VERSION:
        raise RuntimeError("Run metadata TP/SL simulation version uyuşmuyor.")
    write_tp_sl_simulation_checkpoint(
        run_dir / TP_SL_LIFECYCLE_ARTIFACT, lifecycle_records,
        run_metadata=run_metadata,
        payload_store=payload_store,
    )
    write_tp_sl_simulation_checkpoint(
        run_dir / TP_SL_SNAPSHOT_ARTIFACT, snapshot_records,
        run_metadata=run_metadata,
        payload_store=payload_store,
    )
    write_json_file(
        run_dir / TP_SL_SUMMARY_ARTIFACT,
        summary_data or tp_sl_simulation_summary(
            lifecycle_records, snapshot_records
        ),
    )
    if payload_store is not None and checkpoint_payload_manifest:
        payload_store.checkpoint_manifest()


def run_historical_snapshot(analysis_context, *, persist_artifacts=False, lifecycle_mode=False,
                            futures_catalog=None, spot_symbols_cache=None,
                            spot_catalog_available=None, progress_callback=None,
                            worker_config=None, parallel_config=None,
                            historical_ticker_cache=None,
                            market_structure_history_cache=None,
                            market_structure_history_start_ms=None,
                            market_structure_history_end_ms=None):
    worker_config = build_historical_worker_config(
        worker_config.ticker_workers,
        worker_config.funding_workers,
        worker_config.analysis_workers,
    ) if worker_config is not None else HistoricalWorkerConfig()
    parallel_config = parallel_config or parallel_config_from_worker_config(
        worker_config, ACTIVE_PARALLEL_PROFILE_NAME
    )
    symbols = sorted(
        historical_symbols_from_catalog(futures_catalog, analysis_context.effective_time_ms)
        if futures_catalog is not None else get_historical_symbols(analysis_context.effective_time_ms)
    )
    listing_start_by_symbol = {
        str(item.get("symbol")): int(item.get("onboardDate") or 0)
        for item in (futures_catalog or [])
        if item.get("symbol")
    }
    tickers, hourly_cache, failed = [], {}, 0
    # Historical ticker inputs are 1h candles. Every point inside the same UTC
    # hour observes the exact same closed-candle set, so sharing this immutable
    # result across 15m points removes three out of four full-universe requests.
    ticker_bucket = analysis_context.effective_time_ms // (60 * 60_000)
    if historical_ticker_cache is not None:
        stale_cache_keys = [
            key for key in historical_ticker_cache
            if not isinstance(key, tuple)
            or len(key) != 2
            or key[1] != ticker_bucket
        ]
        for key in stale_cache_keys:
            historical_ticker_cache.pop(key, None)
    ticker_cache_hits = 0
    uncached_symbols = []
    for symbol in symbols:
        cache_key = (symbol, ticker_bucket)
        if historical_ticker_cache is None or cache_key not in historical_ticker_cache:
            uncached_symbols.append(symbol)
            continue
        ticker, hourly = copy.deepcopy(historical_ticker_cache[cache_key])
        ticker_cache_hits += 1
        if ticker:
            tickers.append(ticker)
            hourly_cache[symbol] = hourly
    if progress_callback:
        progress_callback(
            f"Historical ticker: {ticker_cache_hits}/{len(symbols)}"
            + (f" ({ticker_cache_hits} cache)" if ticker_cache_hits else "")
        )
    ticker_started = time.monotonic()
    with controlled_thread_pool(
        parallel_config.ticker_workers, "historical-ticker"
    ) as executor:
        futures = {
            executor.submit(
                run_in_request_stage, "HISTORICAL_TICKER",
                build_historical_ticker, symbol, analysis_context.effective_time_ms
            ): symbol
            for symbol in uncached_symbols
        }
        for completed, future in enumerate(as_completed(futures), 1):
            symbol = futures[future]
            try:
                ticker, hourly = future.result()
                if historical_ticker_cache is not None:
                    historical_ticker_cache[(symbol, ticker_bucket)] = copy.deepcopy(
                        (ticker, hourly)
                    )
                if ticker:
                    tickers.append(ticker)
                    hourly_cache[symbol] = hourly
            except QuotaEmergencyError:
                raise
            except Exception:
                failed += 1
            total_completed = ticker_cache_hits + completed
            if (
                progress_callback
                and total_completed % 25 == 0
                and total_completed < len(symbols)
            ):
                progress_callback(
                    f"Historical ticker: {total_completed}/{len(symbols)}"
                )
    ticker_duration = time.monotonic() - ticker_started
    if progress_callback and symbols:
        progress_callback(f"Historical ticker: {len(symbols)}/{len(symbols)}")
    candidates = sorted(
        (ticker for ticker in tickers
         if float(ticker.get("quoteVolume", 0)) >= MIN_QUOTE_VOLUME_24H),
        key=lambda ticker: ticker["symbol"],
    )
    if progress_callback:
        progress_callback(f"Volume candidates: {len(candidates)}")
    results, uncertain, rejected = [], set(), {}
    scanned_at = analysis_context.effective_time_utc.isoformat(timespec="seconds")
    phase_1_by_symbol = {}
    pre_oi_eligible_symbols = 0
    if progress_callback:
        progress_callback(f"Phase 1 local analysis: 0/{len(candidates)}")
    phase_1_started = time.monotonic()
    with controlled_thread_pool(
        parallel_config.phase1_workers, "historical-phase-1"
    ) as executor:
        futures = {
            executor.submit(
                run_in_request_stage, "PHASE_1",
                analyze_symbol_phase_1, ticker, analysis_context.effective_time_ms,
                True, hourly_cache.get(ticker["symbol"]),
            ): ticker["symbol"]
            for ticker in candidates
        }
        for completed, future in enumerate(as_completed(futures), 1):
            symbol = futures[future]
            try:
                phase_1 = future.result()
            except QuotaEmergencyError:
                raise
            except Exception:
                failed += 1
                uncertain.add(symbol)
                phase_1 = None
            if phase_1 and phase_1.get("preOiEligible", phase_1["status"] == "CONTINUE"):
                pre_oi_eligible_symbols += 1
            if phase_1 and phase_1["status"] == "CONTINUE":
                phase_1_by_symbol[symbol] = phase_1
            elif phase_1:
                item = phase_1["result"]
                if "rejected" in item:
                    rejected[item["rejected"]] = rejected.get(item["rejected"], 0) + 1
                else:
                    failed += 1
                    uncertain.add(item.get("symbol", symbol))
            if progress_callback and completed % 25 == 0 and completed < len(candidates):
                progress_callback(f"Phase 1 local analysis: {completed}/{len(candidates)}")
    phase_1_duration = time.monotonic() - phase_1_started
    if progress_callback and candidates:
        progress_callback(f"Phase 1 local analysis: {len(candidates)}/{len(candidates)}")
    survivors = [
        ticker for ticker in candidates if ticker["symbol"] in phase_1_by_symbol
    ]
    if progress_callback:
        progress_callback(f"Phase 1 passed: {len(survivors)}")
    if market_structure_history_cache is not None:
        if (
            market_structure_history_start_ms is None
            or market_structure_history_end_ms is None
        ):
            raise ValueError("Backtest MarketStructure warm-up aralığı eksik.")
        missing_history_symbols = [
            ticker["symbol"] for ticker in survivors
            if ticker["symbol"] not in market_structure_history_cache
        ]
        with controlled_thread_pool(
            parallel_config.phase2_workers, "market-structure-history"
        ) as executor:
            history_futures = {
                executor.submit(
                    run_in_request_stage, "MARKET_STRUCTURE_HISTORY",
                    get_market_structure_backtest_history, symbol,
                    market_structure_history_start_ms,
                    market_structure_history_end_ms,
                    listing_start_by_symbol.get(symbol) or None,
                ): symbol
                for symbol in missing_history_symbols
            }
            for future in as_completed(history_futures):
                symbol = history_futures[future]
                market_structure_history_cache[symbol] = future.result()
        for symbol, phase_1 in phase_1_by_symbol.items():
            phase_1["_marketStructureHistory"] = market_structure_history_cache[symbol]
    funding, funding_available = {}, {}
    if progress_callback:
        progress_callback(f"Funding: 0/{len(survivors)}")
    funding_started = time.monotonic()
    with controlled_thread_pool(
        parallel_config.funding_workers, "historical-funding"
    ) as executor:
        futures = {
            executor.submit(
                run_in_request_stage, "FUNDING",
                get_historical_funding_rate, ticker["symbol"],
                analysis_context.effective_time_ms,
            ): ticker["symbol"]
            for ticker in survivors
        }
        for completed, future in enumerate(as_completed(futures), 1):
            symbol = futures[future]
            try:
                funding[symbol] = future.result()
                funding_available[symbol] = True
            except QuotaEmergencyError:
                raise
            except Exception:
                funding[symbol] = None
                funding_available[symbol] = False
            if progress_callback and completed % 25 == 0 and completed < len(survivors):
                progress_callback(f"Funding: {completed}/{len(survivors)}")
    funding_duration = time.monotonic() - funding_started
    if progress_callback and survivors:
        progress_callback(f"Funding: {len(survivors)}/{len(survivors)}")
    if spot_catalog_available is not None:
        spot_symbols = spot_symbols_cache or set()
        spot_available = spot_catalog_available
    elif spot_symbols_cache is not None:
        spot_symbols, spot_available = spot_symbols_cache, True
    else:
        try:
            spot_symbols = get_spot_symbols(); spot_available = True
        except RuntimeError:
            spot_symbols = set(); spot_available = False
    if progress_callback:
        progress_callback(f"Detailed analysis: 0/{len(survivors)}")
    analysis_started = time.monotonic()
    with controlled_thread_pool(
        parallel_config.phase2_workers, "historical-analysis"
    ) as executor:
        futures = {
            executor.submit(
                run_in_request_stage, "PHASE_2",
                analyze_symbol, ticker, funding.get(ticker["symbol"]),
                analysis_context.effective_time_ms, scanned_at, spot_symbols,
                funding_available.get(ticker["symbol"], False), spot_available, True,
                hourly_cache.get(ticker["symbol"]), phase_1_by_symbol[ticker["symbol"]],
            ): ticker["symbol"]
            for ticker in survivors
        }
        for completed, future in enumerate(as_completed(futures), 1):
            symbol = futures[future]
            try:
                item = future.result()
            except QuotaEmergencyError:
                raise
            except Exception:
                failed += 1
                uncertain.add(symbol)
                item = None
            if item and "uncertain" in item:
                uncertain.add(item["symbol"])
                rejected[item["uncertain"]] = rejected.get(item["uncertain"], 0) + 1
            elif item and "rejected" in item:
                rejected[item["rejected"]] = rejected.get(item["rejected"], 0) + 1
            elif item and "error" in item:
                failed += 1
                uncertain.add(item["symbol"])
            elif item:
                item["signalEvent"] = "HISTORICAL_SNAPSHOT"
                results.append(item)
            if progress_callback and completed % 25 == 0 and completed < len(survivors):
                progress_callback(f"Detailed analysis: {completed}/{len(survivors)}")
    analysis_duration = time.monotonic() - analysis_started
    if progress_callback and survivors:
        progress_callback(f"Detailed analysis: {len(survivors)}/{len(survivors)}")
    if progress_callback:
        progress_callback(f"Matches: {len(results)}")
    results.sort(key=lambda item: (
        item["signalStatus"] != "CONFIRMED", -item["score"], item["symbol"]
    ))
    stage_durations = {
        "tickerStageDurationSeconds": round(ticker_duration, 3),
        "phase1StageDurationSeconds": round(phase_1_duration, 3),
        "fundingStageDurationSeconds": round(funding_duration, 3),
        "analysisStageDurationSeconds": round(analysis_duration, 3),
    }
    return {
        "analysisContext": analysis_context.to_dict(),
        "summary": {
            "activeSymbols": len(symbols), "matchedSymbols": len(results),
            "volumeCandidateSymbols": len(candidates),
            "watchSymbols": sum(x["signalStatus"] == "WATCH" for x in results),
            "confirmedSymbols": sum(x["signalStatus"] == "CONFIRMED" for x in results),
            "longEligibleSymbols": sum(
                isinstance(x.get("longEligibility"), dict)
                and x["longEligibility"].get("eligible") is True
                for x in results
            ),
            "longSuppressedSymbols": sum(
                isinstance(x.get("longEligibility"), dict)
                and x["longEligibility"].get("eligible") is False
                for x in results
            ),
            "phase1PassedSymbols": len(survivors),
            "preOiEligibleSymbols": pre_oi_eligible_symbols,
            "marketStructureAvailableSymbols": sum(
                item.get("marketStructureStatus") == MARKET_STRUCTURE_STATUS_AVAILABLE
                for item in results
            ),
            "marketStructurePartialSymbols": sum(
                item.get("marketStructureStatus") == MARKET_STRUCTURE_STATUS_PARTIAL
                for item in results
            ),
            "marketStructureUnavailableSymbols": sum(
                item.get("marketStructureStatus") == MARKET_STRUCTURE_STATUS_UNAVAILABLE
                for item in results
            ),
            **stage_durations,
        },
        "stageDurations": stage_durations,
        "parallelExecution": {
            key: value for key, value in parallel_config.to_dict().items()
            if key != "postEntryWorkers"
        },
        "rejectionSummary": rejected, "results": results,
        "views": build_long_entry_views(results),
        "uncertainSymbols": uncertain, "failedSymbols": failed,
    }


def apply_lifecycle_step(state, history, results, effective_time_utc, uncertain_symbols, *,
                         continuity_grace_steps=1, model_metadata_ref=None,
                         signal_id_prefix=None):
    seen, events = set(), []
    now = effective_time_utc.isoformat(timespec="seconds")
    for record in history.get("signals", []):
        migrate_breakout_lifecycle_tracking(record)
        migrate_shadow_score_lifecycle(record)
        migrate_opportunity_lifecycle(record)
        migrate_market_phase_lifecycle(record)
    by_id = {record["signalId"]: record for record in history["signals"]}
    for item in results:
        initialize_market_phase_snapshot(item)
        symbol = item["symbol"]
        previous = state.get(symbol)
        seen.add(symbol)
        if previous is None:
            signal_id = (
                f"{signal_id_prefix}:{symbol}:{item['signalTimeMs']}"
                if signal_id_prefix
                else f"{symbol}-{item['signalTimeMs']}"
            )
            event = "NEW"
            record = {
                "signalId": signal_id,
                "symbol": symbol,
                "firstSeenAt": now,
                "lastSeenAt": now,
                "closedAt": None,
                "lifecycleStatus": "ACTIVE",
                "eligibilityVersion": CANDIDATE_ELIGIBILITY_VERSION,
                "initialSignalStatus": item["signalStatus"],
                "latestSignalStatus": item["signalStatus"],
                "initialScore": item["score"],
                "latestScore": item["score"],
                "highestScore": item["score"],
                "initialSetupType": item["setupType"],
                "latestSetupType": item["setupType"],
                "positioningScenario": item["positioningScenario"],
                "signalDirection": item["signalDirection"],
                "signalPrice": item["signalPrice"],
                "signalTimeMs": item["signalTimeMs"],
                "signalTimeUtc": item["signalTimeUtc"],
                "initialSnapshot": build_initial_snapshot(item, model_metadata_ref),
                "outcomes": copy.deepcopy(item["outcomes"]),
                "excursions": copy.deepcopy(item["excursions"]),
                "outcomeSummary": copy.deepcopy(item["outcomeSummary"]),
                "outcomeTrackingStatus": OUTCOME_PENDING,
                "events": [],
                "observedStepCount": 0,
                "missingStepCount": 0,
                **new_breakout_lifecycle_tracking(item),
                **new_shadow_score_lifecycle(item),
                **new_opportunity_lifecycle(item, now),
                **new_market_phase_lifecycle(item, now),
            }
            merge_breakout_lifecycle_tracking(record, item)
            merge_shadow_score_lifecycle(record, item)
            item["opportunityTypeChanged"] = False
            merge_market_phase_lifecycle(record, item, now)
            history["signals"].append(record)
            by_id[signal_id] = record
        else:
            signal_id = previous["signalId"]
            record = by_id[signal_id]
            if item.get("dataQuality") == "PARTIAL":
                event = "UNCHANGED"
                item["rawEvaluation"] = {
                    key: copy.deepcopy(item.get(key))
                    for key in (
                        "signalStatus", "score", "legacyScore", "scores", "scoreDetails",
                        "scoreVersion", "decisionScoreVersion", "setupType",
                        "positioningScenario", "opportunityType", "opportunityTags",
                        "opportunityReasonCodes", "classificationQuality",
                        "opportunityClassificationVersion", "marketPhaseCandidate",
                        "marketPhase", "marketPhaseReasonCodes",
                        "phaseConfirmationCount", "marketPhaseVersion",
                    )
                }
                item.update({
                    "signalStatus": previous["signalStatus"],
                    "score": previous["score"],
                    "legacyScore": previous["score"],
                    "setupType": previous["setupType"],
                    "positioningScenario": previous["positioningScenario"],
                })
                preserve_opportunity_classification_for_partial(item, record)
                merge_market_phase_lifecycle(record, item, now)
            else:
                if previous["signalStatus"] == "WATCH" and item["signalStatus"] == "CONFIRMED":
                    event = "UPGRADED"
                elif previous["signalStatus"] == "CONFIRMED" and item["signalStatus"] == "WATCH":
                    event = "DOWNGRADED"
                elif (
                    abs(item["score"] - previous["score"]) >= 5
                    or item["setupType"] != previous["setupType"]
                    or item["positioningScenario"] != previous["positioningScenario"]
                ):
                    event = "UPDATED"
                else:
                    event = "UNCHANGED"
                record.update({
                    "latestSignalStatus": item["signalStatus"],
                    "latestScore": item["score"],
                    "highestScore": max(record["highestScore"], item["score"]),
                    "latestSetupType": item["setupType"],
                    "positioningScenario": item["positioningScenario"],
                })
                merge_breakout_lifecycle_tracking(record, item)
                merge_shadow_score_lifecycle(record, item)
                item["opportunityTypeChanged"] = merge_opportunity_lifecycle(
                    record, item, now
                )
                merge_market_phase_lifecycle(record, item, now)
            record.update({"lastSeenAt": now, "missingStepCount": 0})
        record["observedStepCount"] += 1
        record["events"].append({
            "event": event,
            "time": now,
            "score": item["score"],
            "status": item["signalStatus"],
        })
        state[symbol] = {
            "signalId": signal_id,
            "eligibilityVersion": CANDIDATE_ELIGIBILITY_VERSION,
            "signalStatus": item["signalStatus"],
            "score": item["score"],
            "setupType": item["setupType"],
            "positioningScenario": item["positioningScenario"],
        }
        item.update({
            "signalId": signal_id,
            "signalEvent": event,
            "lifecycleBreakoutTracking": breakout_lifecycle_view(record),
            "lifecycleShadowScores": shadow_score_lifecycle_view(record),
            "lifecycleOpportunityClassification": opportunity_lifecycle_view(record),
            "lifecycleMarketPhase": market_phase_lifecycle_view(record),
        })
        events.append({"symbol": symbol, "signalId": signal_id, "event": event})
    for symbol in list(state):
        if symbol in seen or symbol in uncertain_symbols:
            continue
        record = by_id[state[symbol]["signalId"]]
        record["missingStepCount"] += 1
        if record["missingStepCount"] > continuity_grace_steps:
            record.update({"closedAt": now, "lifecycleStatus": "EXPIRED"})
            record["events"].append({
                "event": "EXPIRED",
                "time": now,
                "score": state[symbol]["score"],
                "status": state[symbol]["signalStatus"],
            })
            events.append({
                "symbol": symbol,
                "signalId": record["signalId"],
                "event": "EXPIRED",
            })
            del state[symbol]
    return events


def update_signal_lifecycle(results, scanned_at, uncertain_symbols=None, current_prices=None):
    uncertain_symbols = uncertain_symbols or set()
    current_prices = current_prices or {}
    state = load_json_file(STATE_PATH, {})
    history = load_json_file(HISTORY_PATH, {"signals": []})
    for record in history.get("signals", []):
        migrate_legacy_history_record(record)
        original_signal_price = record["signalPrice"]
        record.setdefault(
            "firstObservedPrice", record.get("latestPrice", original_signal_price)
        )
        record.setdefault(
            "entryGapPct",
            (record["firstObservedPrice"] - original_signal_price)
            / original_signal_price
            * 100,
        )
    history_by_id = {
        item["signalId"]: item for item in history.get("signals", [])
    }
    active_symbols = set()
    event_counts = {
        "NEW": 0,
        "UPDATED": 0,
        "UPGRADED": 0,
        "DOWNGRADED": 0,
        "UNCHANGED": 0,
        "EXPIRED": 0,
    }
    for symbol, previous in list(state.items()):
        previous_version = (
            previous.get("eligibilityVersion")
            if isinstance(previous, dict)
            else None
        )
        if previous_version == CANDIDATE_ELIGIBILITY_VERSION:
            continue
        state.pop(symbol, None)
        signal_id = previous.get("signalId") if isinstance(previous, dict) else None
        record = history_by_id.get(signal_id)
        if record is not None and record.get("lifecycleStatus") == "ACTIVE":
            record.update({
                "closedAt": scanned_at,
                "lifecycleStatus": "EXPIRED",
                "closedReason": "ELIGIBILITY_VERSION_CHANGED",
            })
            record.setdefault(
                "eligibilityVersion",
                previous_version or LEGACY_CANDIDATE_ELIGIBILITY_VERSION,
            )
            record.setdefault("events", []).append({
                "event": "EXPIRED",
                "time": scanned_at,
                "score": previous.get("score"),
                "status": previous.get("signalStatus"),
                "reason": "ELIGIBILITY_VERSION_CHANGED",
                "nextEligibilityVersion": CANDIDATE_ELIGIBILITY_VERSION,
            })
            event_counts["EXPIRED"] += 1
    first_seen_epoch_ms = int(datetime.fromisoformat(scanned_at).timestamp() * 1000)

    for item in results:
        initialize_market_phase_snapshot(item)
        symbol = item["symbol"]
        active_symbols.add(symbol)
        previous = state.get(symbol)
        if previous is not None and item.get("dataQuality") == "PARTIAL":
            item["rawEvaluation"] = {
                "signalStatus": item["signalStatus"],
                "score": item["score"],
                "legacyScore": item.get("legacyScore", item["score"]),
                "scores": copy.deepcopy(item.get("scores", {})),
                "scoreDetails": copy.deepcopy(item.get("scoreDetails", {})),
                "scoreVersion": item.get("scoreVersion"),
                "decisionScoreVersion": item.get("decisionScoreVersion"),
                "setupType": item["setupType"],
                "positioningScenario": item["positioningScenario"],
                "opportunityType": item.get("opportunityType"),
                "opportunityTags": copy.deepcopy(item.get("opportunityTags", [])),
                "opportunityReasonCodes": copy.deepcopy(
                    item.get("opportunityReasonCodes", [])
                ),
                "classificationQuality": item.get("classificationQuality"),
                "opportunityClassificationVersion": item.get(
                    "opportunityClassificationVersion"
                ),
            }
        if previous is None:
            signal_id = (
                f"{symbol}-{item['signalCandleOpenTime']}-{first_seen_epoch_ms}"
            )
            event = "NEW"
        else:
            signal_id = previous["signalId"]
            if item.get("dataQuality") == "PARTIAL":
                event = "UNCHANGED"
            elif (
                previous["signalStatus"] == "WATCH"
                and item["signalStatus"] == "CONFIRMED"
            ):
                event = "UPGRADED"
            elif (
                previous["signalStatus"] == "CONFIRMED"
                and item["signalStatus"] == "WATCH"
            ):
                event = "DOWNGRADED"
            elif (
                abs(item["score"] - previous["score"]) >= 5
                or item["setupType"] != previous["setupType"]
                or item["positioningScenario"] != previous["positioningScenario"]
            ):
                event = "UPDATED"
            else:
                event = "UNCHANGED"
        item["signalId"] = signal_id
        item["signalEvent"] = event
        event_counts[event] += 1
        record = history_by_id.get(signal_id)
        if record is None:
            original_signal_price = item["analysisPrice"]
            current_return = (
                (item["currentPrice"] - original_signal_price)
                / original_signal_price
                * 100
            )
            record = {
                "signalId": signal_id,
                "symbol": symbol,
                "firstSeenAt": scanned_at,
                "lastSeenAt": scanned_at,
                "closedAt": None,
                "lifecycleStatus": "ACTIVE",
                "eligibilityVersion": CANDIDATE_ELIGIBILITY_VERSION,
                "initialSignalStatus": item["signalStatus"],
                "latestSignalStatus": item["signalStatus"],
                "initialScore": item["score"],
                "highestScore": item["score"],
                "latestScore": item["score"],
                "initialSetupType": item["setupType"],
                "latestSetupType": item["setupType"],
                "positioningScenario": item["positioningScenario"],
                "signalPrice": original_signal_price,
                "signalCandleCloseTime": item["signalCandleCloseTime"],
                "firstObservedPrice": item["currentPrice"],
                "entryGapPct": current_return,
                "latestPrice": item["currentPrice"],
                "currentReturnPct": current_return,
                "bestObservedReturnPct": current_return,
                "worstObservedReturnPct": current_return,
                "events": [],
                "signalDirection": item["signalDirection"],
                "signalTimeMs": item["signalTimeMs"],
                "signalTimeUtc": item["signalTimeUtc"],
                "initialSnapshot": build_initial_snapshot(item),
                "outcomes": copy.deepcopy(item["outcomes"]),
                "excursions": copy.deepcopy(item["excursions"]),
                "outcomeSummary": copy.deepcopy(item["outcomeSummary"]),
                "outcomeTrackingStatus": OUTCOME_PENDING,
                **new_breakout_lifecycle_tracking(item),
                **new_shadow_score_lifecycle(item),
                **new_opportunity_lifecycle(item, scanned_at),
                **new_market_phase_lifecycle(item, scanned_at),
            }
            merge_breakout_lifecycle_tracking(record, item)
            merge_shadow_score_lifecycle(record, item)
            item["opportunityTypeChanged"] = False
            merge_market_phase_lifecycle(record, item, scanned_at)
            history["signals"].append(record)
            history_by_id[signal_id] = record
        else:
            original_signal_price = record["signalPrice"]
            record.setdefault(
                "firstObservedPrice", record.get("latestPrice", original_signal_price)
            )
            record.setdefault(
                "entryGapPct",
                (record["firstObservedPrice"] - original_signal_price)
                / original_signal_price
                * 100,
            )
            current_return = (
                (item["currentPrice"] - original_signal_price)
                / original_signal_price
                * 100
            )
            record.update({
                "lastSeenAt": scanned_at,
                "lifecycleStatus": "ACTIVE",
                "closedAt": None,
                "highestScore": max(record["highestScore"], item["score"]),
                "latestPrice": item["currentPrice"],
                "currentReturnPct": current_return,
                "bestObservedReturnPct": max(
                    record["bestObservedReturnPct"], current_return
                ),
                "worstObservedReturnPct": min(
                    record["worstObservedReturnPct"], current_return
                ),
            })
            if item.get("dataQuality") != "PARTIAL":
                record.update({
                    "latestSignalStatus": item["signalStatus"],
                    "latestScore": item["score"],
                    "latestSetupType": item["setupType"],
                    "positioningScenario": item["positioningScenario"],
                })
                merge_breakout_lifecycle_tracking(record, item)
                merge_shadow_score_lifecycle(record, item)
                item["opportunityTypeChanged"] = merge_opportunity_lifecycle(
                    record, item, scanned_at
                )
                merge_market_phase_lifecycle(record, item, scanned_at)
            else:
                preserve_opportunity_classification_for_partial(item, record)
                merge_market_phase_lifecycle(record, item, scanned_at)
        if event != "UNCHANGED":
            record["events"].append({
                "event": event,
                "time": scanned_at,
                "score": item["score"],
                "status": item["signalStatus"],
            })
        item.update({
            "signalDirection": record["signalDirection"],
            "signalTimeMs": record["signalTimeMs"],
            "signalTimeUtc": record["signalTimeUtc"],
            "outcomes": copy.deepcopy(record["outcomes"]),
            "excursions": copy.deepcopy(record["excursions"]),
            "outcomeSummary": copy.deepcopy(record["outcomeSummary"]),
            "outcomeTrackingStatus": record["outcomeTrackingStatus"],
            "signalPrice": record["signalPrice"],
            "currentReturnPct": record["currentReturnPct"],
            "bestObservedReturnPct": record["bestObservedReturnPct"],
            "worstObservedReturnPct": record["worstObservedReturnPct"],
            "firstSeenAt": record["firstSeenAt"],
            "firstObservedPrice": record["firstObservedPrice"],
            "entryGapPct": record["entryGapPct"],
            "distanceFromSignalPct": record["currentReturnPct"],
            "lifecycleBreakoutTracking": breakout_lifecycle_view(record),
            "lifecycleShadowScores": shadow_score_lifecycle_view(record),
            "lifecycleOpportunityClassification": opportunity_lifecycle_view(record),
            "lifecycleMarketPhase": market_phase_lifecycle_view(record),
        })
        status_for_state = (
            previous["signalStatus"]
            if previous and item.get("dataQuality") == "PARTIAL"
            else item["signalStatus"]
        )
        score_for_state = (
            previous["score"]
            if previous and item.get("dataQuality") == "PARTIAL"
            else item["score"]
        )
        setup_for_state = (
            previous["setupType"]
            if previous and item.get("dataQuality") == "PARTIAL"
            else item["setupType"]
        )
        positioning_for_state = (
            previous["positioningScenario"]
            if previous and item.get("dataQuality") == "PARTIAL"
            else item["positioningScenario"]
        )
        if previous and item.get("dataQuality") == "PARTIAL":
            item.update({
                "signalStatus": status_for_state,
                "score": score_for_state,
                "legacyScore": score_for_state,
                "setupType": setup_for_state,
                "positioningScenario": positioning_for_state,
            })
        # ``signalStatus`` above is the canonical lifecycle-retained status.
        # Role-policy OBSERVE remains tied to this evaluation's frozen raw
        # classifier result and cannot apply a cap in Release B.
        policy = item.get("marketStructureRolePolicy")
        if isinstance(policy, dict):
            raw_policy_status = item.get(
                "rawSignalStatus", policy.get("rawSignalStatus")
            )
            policy["rawSignalStatus"] = raw_policy_status
            policy["effectiveSignalStatus"] = raw_policy_status
            policy["policyStatusCap"] = None
            item["rawSignalStatus"] = raw_policy_status
            item["effectiveSignalStatus"] = raw_policy_status
        state[symbol] = {
            "signalId": signal_id,
            "eligibilityVersion": CANDIDATE_ELIGIBILITY_VERSION,
            "firstSeenAt": record["firstSeenAt"],
            "lastSeenAt": scanned_at,
            "lastSignalCandleOpenTime": item["signalCandleOpenTime"],
            "signalStatus": status_for_state,
            "score": score_for_state,
            "setupType": setup_for_state,
            "positioningScenario": positioning_for_state,
        }
        canonical_observation = build_candidate_observation(
            _ensure_long_entry_contract(item),
            canonical_lifecycle={
                "signalId": signal_id,
                "signalTimeMs": record.get("signalTimeMs"),
                "signalPrice": record.get("signalPrice"),
            },
        )
        item.update({
            field: copy.deepcopy(canonical_observation.get(field))
            for field in (
                "candidateObservationVersion", "candidateObservationId",
                "candidateObservationTimeMs", "candidateObservationTimeSource",
                "candidateObservationEvidenceEligible",
                "marketEpisodeId", "marketEpisodeIdentitySource",
                "marketEpisodeSignalTimeMs", "marketEpisodeSignalPrice",
                "reverseShortEligibility", "candidateVisibility",
                "isolationInvariants",
            )
        })

    for symbol in set(state) - active_symbols:
        if symbol in uncertain_symbols:
            continue
        previous = state.pop(symbol)
        record = history_by_id.get(previous["signalId"])
        if record is not None:
            latest_price = current_prices.get(symbol)
            if latest_price is not None:
                current_return = (
                    (latest_price - record["signalPrice"])
                    / record["signalPrice"]
                    * 100
                )
                record.update({
                    "latestPrice": latest_price,
                    "currentReturnPct": current_return,
                    "bestObservedReturnPct": max(
                        record["bestObservedReturnPct"], current_return
                    ),
                    "worstObservedReturnPct": min(
                        record["worstObservedReturnPct"], current_return
                    ),
                })
            record.update({"closedAt": scanned_at, "lifecycleStatus": "EXPIRED"})
            record["events"].append({
                "event": "EXPIRED",
                "time": scanned_at,
                "score": previous["score"],
                "status": previous["signalStatus"],
            })
        event_counts["EXPIRED"] += 1
    write_json_file(STATE_PATH, state)
    write_json_file(HISTORY_PATH, history)
    return event_counts


def update_long_signal_lifecycle(results, scanned_at, uncertain_symbols=None):
    """Persist the isolated live LONG branch beside the canonical lifecycle."""
    long_state_path = STATE_PATH.with_name("long_scanner_state.json")
    long_history_path = HISTORY_PATH.with_name("long_signal_history.json")
    state_store = load_json_file(long_state_path, None)
    history = load_json_file(long_history_path, None)
    if state_store is None:
        state_store = new_long_live_store(
            "STATE",
            enforcement_enabled=PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED,
        )
    else:
        validate_long_live_store(
            state_store,
            "STATE",
            enforcement_enabled=PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED,
        )
    if history is None:
        history = new_long_live_store(
            "HISTORY",
            enforcement_enabled=PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED,
        )
    else:
        validate_long_live_store(
            history,
            "HISTORY",
            enforcement_enabled=PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED,
        )
    state = state_store["state"]
    candidates = [
        build_candidate_observation(
            _ensure_long_entry_contract(item),
            canonical_lifecycle={
                "signalId": item.get("signalId"),
                "signalTimeMs": item.get("signalTimeMs"),
            },
        )
        for item in results
    ]
    long_results, events = apply_long_lifecycle_step(
        state,
        history,
        candidates,
        scanned_at,
        set(uncertain_symbols or ()),
        continuity_grace_steps=0,
    )
    by_symbol = {item.get("symbol"): item for item in long_results}
    for item in results:
        long_item = by_symbol.get(item.get("symbol"))
        if long_item is None:
            item.update({"longSignalId": None, "longSignalEvent": "REJECTED"})
        else:
            item.update({
                "longSignalId": long_item.get("longSignalId"),
                "longSignalEvent": long_item.get("longSignalEvent"),
                "rawSignalStatus": long_item.get("rawSignalStatus"),
                "effectiveSignalStatus": long_item.get("effectiveSignalStatus"),
            })
    state_store["state"] = state
    write_json_file(long_state_path, state_store)
    write_json_file(long_history_path, history)
    return events


def live_role_policy_store_identity(store_kind):
    kind = str(store_kind).upper()
    if kind not in {"EPISODE", "OUTCOME"}:
        raise ValueError("store_kind EPISODE veya OUTCOME olmalıdır.")
    return {
        "policyVersion": ROLE_POLICY_VERSION,
        "policyMode": ROLE_POLICY_MODE,
        "rolePolicySemanticManifestHash": ROLE_POLICY_OBSERVE_MANIFEST_HASH,
        "rolePolicyEvidenceManifestVersion": (
            ROLE_POLICY_EVIDENCE_MANIFEST_VERSION
        ),
        "rolePolicyEvidenceManifestHash": ROLE_POLICY_EVIDENCE_MANIFEST_HASH,
        "roleLifecycleKernelVersion": ROLE_LIFECYCLE_KERNEL_VERSION,
        "roleLifecycleKernelSemanticManifestHash": (
            ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH
        ),
        "episodeSchemaVersion": ROLE_POLICY_EPISODE_SCHEMA_VERSION,
        "candidateObservationVersion": CANDIDATE_OBSERVATION_VERSION,
        "marketEpisodeIdentityVersion": (
            ROLE_POLICY_MARKET_EPISODE_IDENTITY_VERSION
        ),
        "outcomeSchemaVersion": (
            ROLE_POLICY_OUTCOME_SCHEMA_VERSION if kind == "OUTCOME" else None
        ),
        "schemaVersion": (
            "role-policy-live-store-v1.4.0"
            if kind == "EPISODE"
            else "role-policy-live-outcome-store-v1.4.0"
        ),
    }


def role_policy_validation_identity():
    """Return the exact semantic header for every standalone validation file."""

    return {
        "rolePolicyVersion": ROLE_POLICY_VERSION,
        "rolePolicyMode": ROLE_POLICY_MODE,
        "rolePolicySemanticManifestHash": ROLE_POLICY_OBSERVE_MANIFEST_HASH,
        "rolePolicyEvidenceManifestVersion": (
            ROLE_POLICY_EVIDENCE_MANIFEST_VERSION
        ),
        "rolePolicyEvidenceManifestHash": ROLE_POLICY_EVIDENCE_MANIFEST_HASH,
        "roleLifecycleKernelVersion": ROLE_LIFECYCLE_KERNEL_VERSION,
        "roleLifecycleKernelSemanticManifestHash": (
            ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH
        ),
        "episodeSchemaVersion": ROLE_POLICY_EPISODE_SCHEMA_VERSION,
        "outcomeSchemaVersion": ROLE_POLICY_OUTCOME_SCHEMA_VERSION,
        "validationSchemaVersion": ROLE_POLICY_VALIDATION_SCHEMA_VERSION,
    }


def validate_live_role_policy_store(store, *, store_kind, path=None):
    """Reject non-empty live sidecars with missing or mixed semantic identity."""

    if not isinstance(store, dict):
        raise ValueError(f"Live role-policy store object değil: {path}")
    episodes = store.get("episodes")
    non_empty = bool(episodes) or any(
        key in store for key in ("policyVersion", "schemaVersion", "updatedAt")
    )
    if not non_empty:
        return
    expected = live_role_policy_store_identity(store_kind)
    for field, value in expected.items():
        if field not in store:
            raise ValueError(
                f"Live role-policy store identity eksik: {field} ({path})."
            )
        if store.get(field) != value:
            raise ValueError(
                f"Live role-policy store identity uyuşmuyor: {field} ({path})."
            )


def update_live_role_policy_tracking(results, scanned_at, server_time_ms):
    """Persist the live OBSERVE path without feeding any production consumer."""

    episode_path = STATE_PATH.with_name("role_policy_live_episodes.json")
    outcome_path = STATE_PATH.with_name(
        "role_policy_live_counterfactual_outcomes.json"
    )
    observation_path = STATE_PATH.with_name("role_policy_live_observations.jsonl")
    validation_path = STATE_PATH.with_name("role_policy_live_validation.json")
    canonical_history = load_json_file(HISTORY_PATH, {"signals": []})
    persisted = load_json_file(episode_path, {"episodes": []})
    prior_outcomes = load_json_file(outcome_path, {"episodes": []})
    validate_live_role_policy_store(
        persisted, store_kind="EPISODE", path=episode_path
    )
    validate_live_role_policy_store(
        prior_outcomes, store_kind="OUTCOME", path=outcome_path
    )
    evaluation_time_ms = int(
        datetime.fromisoformat(str(scanned_at)).timestamp() * 1000
    )
    detached_candidates = [copy.deepcopy(item) for item in results]
    episodes = update_live_policy_episodes(
        detached_candidates,
        canonical_history=canonical_history,
        persisted_episodes=persisted.get("episodes", []),
        evaluation_time_ms=evaluation_time_ms,
    )
    # Persist the causal path before any outcome request. A quota/network error
    # may delay research outcomes but cannot lose the scanner observation.
    write_json_file(episode_path, {
        **live_role_policy_store_identity("EPISODE"),
        "updatedAt": scanned_at,
        "episodes": episodes,
    })
    observations = []
    for episode in episodes:
        for event in episode.get("counterfactualPolicyPathEvents", []):
            observations.append({
                "policyEpisodeId": episode.get("policyEpisodeId"),
                "marketEpisodeId": episode.get("marketEpisodeId"),
                "symbol": episode.get("symbol"),
                **copy.deepcopy(event),
            })
    write_text_atomic(
        observation_path,
        "".join(
            json.dumps(item, ensure_ascii=False) + "\n"
            for item in observations
        ),
    )
    with evaluation_candle_cache_scope():
        evaluated = evaluate_live_policy_episodes(
            episodes,
            prior_evaluated_episodes=prior_outcomes.get("episodes", []),
            server_time_ms=int(server_time_ms),
            candle_provider=get_evaluation_candles,
        )
    write_json_file(outcome_path, {
        **live_role_policy_store_identity("OUTCOME"),
        "updatedAt": scanned_at,
        "episodes": evaluated,
    })
    validation = build_policy_validation_report(
        # Live persistence reports point metrics, coverage and reachability.
        # The frozen 10k cluster bootstrap belongs to batch/untouched
        # finalization and must not add latency to every scanner pass.
        evaluated, bootstrap_iterations=0
    )
    validation.update({
        **role_policy_validation_identity(),
        "validationContext": "LIVE_CANARY_OBSERVE",
        "minimumOutcomeCoverage": 0.80,
        "updatedAt": scanned_at,
    })
    write_json_file(validation_path, validation)
    by_market_episode = {
        item.get("marketEpisodeId"): item for item in episodes
    }
    for candidate in results:
        episode = by_market_episode.get(candidate.get("marketEpisodeId"))
        if episode is not None:
            candidate["liveRolePolicyEpisodeId"] = episode.get(
                "policyEpisodeId"
            )
    return {
        "episodeCount": len(episodes),
        "evaluatedOutcomeCount": sum(
            item.get("counterfactualOutcomeStatus") == "COMPLETE"
            for item in evaluated
        ),
        "pendingOutcomeCount": sum(
            str(item.get("counterfactualOutcomeStatus", "")).startswith("PENDING")
            for item in evaluated
        ),
        "censoredOutcomeCount": sum(
            item.get("counterfactualOutcomeStatus") == "POLICY_OUTCOME_CENSORED"
            for item in evaluated
        ),
    }


def enrich_live_operation_results(results, market_rvol_values):
    """Attach display-only live context after the full market scan is known."""

    clean_rvol = [
        float(value) for value in market_rvol_values
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        and math.isfinite(float(value))
    ]
    market_median_rvol = statistics.median(clean_rvol) if clean_rvol else None
    for item in results:
        raw = item.pop("_liveOperationRaw", None)
        if not isinstance(raw, dict):
            continue
        try:
            try:
                target_aware = _target_aware_structure_from_result(item)
            except (KeyError, TypeError, ValueError, RuntimeError):
                target_aware = None
            try:
                downside_target_aware = _downside_target_aware_structure_from_result(item)
            except (KeyError, TypeError, ValueError, RuntimeError):
                downside_target_aware = None
            item["liveOperation"] = build_live_operation_context(
                item,
                candles15m=raw.get("candles15m") or [],
                oi_records=raw.get("oiRecords") or [],
                market_median_rvol15m=market_median_rvol,
                target_aware=target_aware,
                downside_target_aware=downside_target_aware,
            )
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            item["liveOperation"] = {
                "version": "live-operation-visibility-v1.0.0",
                "movementCapabilityStatus": "UNAVAILABLE",
                "movementCapabilityPass": None,
                "genesisState": None,
                "isHighOverextended": None,
                "fresh": None,
                "downFloorCapable": None,
                "upperBurdenTP3": None,
                "tailState": "UNAVAILABLE",
                "tailRiskPercentile": None,
                "strictT0Candidate": False,
                "strictT0Status": "UNKNOWN",
                "positiveContext": [],
                "warnings": [f"LIVE_CONTEXT_UNAVAILABLE:{error}"],
                "decisionImpact": "DISPLAY_ONLY",
            }
    return market_median_rvol


def _operation_cell(value, *, unavailable="N/A"):
    if value is True:
        return "YES"
    if value is False:
        return "NO"
    if value is None:
        return unavailable
    return str(value)


def print_results(summary, results):
    views = build_long_entry_views(results)
    long_results = [
        results[reference["resultIndex"]]
        for reference in views["longEntryResults"]["references"]
    ]
    suppressed_count = views["longSuppressedResults"]["count"]
    print(f"Aktif USDT perpetual: {summary['activeSymbols']}")
    print(f"Hacim filtresini geçen: {summary['volumeFilteredSymbols']}")
    print(f"Ön filtreden geçen: {summary['prefilterPassedSymbols']}")
    print(f"1 saatlik analiz yapılan: {summary['hourlyAnalyzedSymbols']}")
    print(f"Başarısız sembol isteği: {summary['failedSymbols']}")
    print(f"Filtreleri geçen aday: {summary['matchedSymbols']}")
    print(f"WATCH aday: {summary['watchSymbols']}")
    print(f"CONFIRMED aday: {summary['confirmedSymbols']}")
    print(f"PROD-4 LONG giriş adayı: {len(long_results)}")
    print(f"PROD-4 ile LONG bastırılan: {suppressed_count}")
    print(f"Spot verisi alınabilen aday: {summary['spotValidatedSymbols']}")
    print(f"Yeni sinyal: {summary['newSignals']}")
    print(f"Güncellenen: {summary['updatedSignals']}")
    print(f"CONFIRMED'a yükselen: {summary['upgradedSignals']}")
    print(f"CONFIRMED'dan düşen: {summary['downgradedSignals']}")
    print(f"Aynı kalan: {summary['unchangedSignals']}")
    print(f"Süresi dolan: {summary['expiredSignals']}")
    print(f"Outcome değerlendirilen horizon: {summary['evaluatedOutcomeHorizons']}")
    print(f"Outcome tamamlanan sinyal: {summary['completedOutcomeSignals']}")
    print(f"Outcome hâlâ bekleyen sinyal: {summary['pendingOutcomeSignals']}")
    print(f"Outcome veri isteği başarısız sembol: {summary['failedOutcomeSymbols']}")
    operational_results = [
        item for item in results if isinstance(item.get("liveOperation"), dict)
    ]
    if operational_results:
        print()
        print("LIVE OPERATIONAL VIEW (display-only; seçim mantığını etkilemez)")
        print(
            f"{'SYMBOL':<15}{'MOV':<8}{'STRICT':<15}{'GENESIS':<25}"
            f"{'HIGHOVER':<10}{'FRESH':<8}{'FLOOR':<8}{'BURDEN':<8}{'TAIL':<18}"
        )
        for item in operational_results:
            operation = item["liveOperation"]
            movement = operation.get("movementCapabilityStatus")
            strict = operation.get("strictT0Status")
            genesis = operation.get("genesisState") or "N/A"
            tail = operation.get("tailState") or "N/A"
            percentile = operation.get("tailRiskPercentile")
            if isinstance(percentile, (int, float)) and not isinstance(percentile, bool):
                tail = f"{tail}/{float(percentile):.2f}"
            print(
                f"{item.get('symbol', 'N/A'):<15}{movement:<8}{strict:<15}{genesis:<25}"
                f"{_operation_cell(operation.get('isHighOverextended')):<10}"
                f"{_operation_cell(operation.get('fresh')):<8}"
                f"{_operation_cell(operation.get('downFloorCapable')):<8}"
                f"{_operation_cell(operation.get('upperBurdenTP3')):<8}{tail:<18}"
            )
            positives = operation.get("positiveContext") or []
            warnings = operation.get("warnings") or []
            context_parts = []
            if positives:
                context_parts.append("+ " + ", ".join(positives))
            if warnings:
                context_parts.append("WARN: " + ", ".join(warnings))
            if context_parts:
                print(" " * 3 + " | ".join(context_parts))
        strict_count = sum(
            item["liveOperation"].get("strictT0Candidate") is True
            for item in operational_results
        )
        print(f"STRICT_T0_CANDIDATE: {strict_count}/{len(operational_results)}")
    if not long_results:
        print("Bu taramada LONG girişe uygun aday bulunamadı.")
        return
    print()
    print(
        f"{'#':<3}{'EVENT':<11}{'STATUS':<11}{'SYMBOL':<14}{'LEGACY':<8}"
        f"{'OPP':<6}{'SETUPQ':<8}{'RISK':<6}{'CONF':<6}{'SETUP':<27}"
        f"{'1H%':<7}{'ATRx':<7}{'RVOL':<8}"
    )
    for index, item in enumerate(long_results, 1):
        shadow = item.get("scores", {})
        print(
            f"{index:<3}{item['signalEvent']:<11}{item['signalStatus']:<11}"
            f"{item['symbol']:<14}{item['score']:<8}{shadow.get('opportunity', 0):<6}"
            f"{shadow.get('setupQuality', 0):<8}{shadow.get('risk', 0):<6}"
            f"{shadow.get('confidence', 0):<6}{item['setupType']:<27}"
            f"{item['priceChange1hPct']:<7.2f}{item['normalizedMove1h']:<7.2f}"
            f"{item['relativeVolume15m']:<8.2f}"
        )
        print(f"   Spot: {item['spotConfirmation']} | Trend: {item['trend1h']}" + (f" | Warnings: {', '.join(item['warnings'])}" if item["warnings"] else ""))


def print_historical_results(analysis_context, run_directory, summary, outcome_summary_data):
    print(f"Mod: {HISTORICAL_MODE}")
    print(f"İstenen zaman: {analysis_context.requested_time_utc.isoformat(timespec='seconds')}")
    print(f"Efektif zaman: {analysis_context.effective_time_utc.isoformat(timespec='seconds')}")
    print(f"Run klasörü: {run_directory}")
    print(f"Historical aday: {summary['matchedSymbols']}")
    print(f"WATCH: {summary['watchSymbols']}")
    print(f"CONFIRMED: {summary['confirmedSymbols']}")
    print(f"PROD-4 LONG giriş adayı: {summary.get('longEligibleSymbols', 0)}")
    print(f"PROD-4 ile LONG bastırılan: {summary.get('longSuppressedSymbols', 0)}")
    print(f"15m sonucu değerlendirilen: {outcome_summary_data['evaluated15m']}")
    print(f"1h sonucu değerlendirilen: {outcome_summary_data['evaluated1h']}")
    print(f"4h sonucu değerlendirilen: {outcome_summary_data['evaluated4h']}")
    print(f"Pending outcome: {outcome_summary_data['pendingSignalCount']}")


def scan_filters():
    return {
        "candidateEligibilityVersion": CANDIDATE_ELIGIBILITY_VERSION,
        "prod4": {
            "manifestVersion": PROD_4_FILTER_MANIFEST_VERSION,
            "manifestHash": PROD_4_FILTER_MANIFEST_HASH,
            "consumerScope": "LONG_ENTRY_ONLY",
            "enforcementSwitchVersion": PROD_4_ENFORCEMENT_SWITCH_VERSION,
            "enforcementEnabled": PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED,
        },
        "minQuoteVolume24h": MIN_QUOTE_VOLUME_24H,
        "minPriceChange1hPct": MIN_PRICE_CHANGE_1H_PCT,
        "maxPriceChange1hPct": MAX_PRICE_CHANGE_1H_PCT,
        "minAtrPct1h": MIN_ATR_PCT_1H,
        "minRelativeVolume15m": MIN_RELATIVE_VOLUME_15M,
        "minNormalizedMoveAtr": MIN_NORMALIZED_MOVE_ATR,
        "confirmedMinPriceChange1hPct": CONFIRMED_MIN_PRICE_CHANGE_1H_PCT,
        "confirmedMinRelativeVolume15m": CONFIRMED_MIN_RELATIVE_VOLUME_15M,
        "confirmedMinNormalizedMoveAtr": CONFIRMED_MIN_NORMALIZED_MOVE_ATR,
    }


def write_results_json(scanned_at, analysis_context, summary, rejection_summary, results):
    output = {
        "scannedAt": scanned_at,
        "modelMetadata": build_model_metadata(),
        "analysisContext": analysis_context.to_dict(),
        "filters": scan_filters(),
        "summary": summary, "rejectionSummary": rejection_summary, "results": results,
        "views": build_long_entry_views(results),
    }
    write_json_file(RESULTS_PATH, output)


def create_historical_run_directory(effective_time_utc):
    HISTORICAL_RUNS_PATH.mkdir(parents=True, exist_ok=True)
    base_name = effective_time_utc.strftime("%Y-%m-%dT%H-%M-%SZ")
    for index in range(1000):
        suffix = "" if index == 0 else f"__run-{index:03d}"
        candidate = HISTORICAL_RUNS_PATH / f"{base_name}{suffix}"
        try:
            candidate.mkdir()
            return candidate
        except FileExistsError:
            continue
    raise RuntimeError("Tarihsel run klasörü oluşturulamadı.")


def metric_summary(values, prefix):
    return {f"average{prefix}": statistics.mean(values) if values else None,
            f"median{prefix}": statistics.median(values) if values else None}


def build_backtest_summary(batch_context, history, timeline, failed_points, outcome_data,
                           request_counts=None, model_metadata=None,
                           snapshot_outcome_data=None, tp_sl_summary_data=None,
                           quota_summary=None, parallel_execution=None,
                           benchmark_scope=None, candidate_variant_summary_data=None):
    records = history["signals"]
    event_counts = {name: sum(event["event"] == name for record in records for event in record["events"])
                    for name in ("NEW", "UPDATED", "UPGRADED", "DOWNGRADED", "UNCHANGED", "EXPIRED")}
    event_summary = {"newCount": event_counts["NEW"], "updatedCount": event_counts["UPDATED"],
                     "upgradedCount": event_counts["UPGRADED"], "downgradedCount": event_counts["DOWNGRADED"],
                     "unchangedCount": event_counts["UNCHANGED"], "expiredCount": event_counts["EXPIRED"]}
    horizon_stats = {}
    for name in OUTCOME_HORIZONS_MINUTES:
        values = [record["outcomes"][name]["returnPct"] for record in records if record["outcomes"][name]["status"] == OUTCOME_EVALUATED]
        base = outcome_data["horizons"][name]
        horizon_stats[name] = {**base, "averageReturnPct": statistics.mean(values) if values else None,
                               "medianReturnPct": statistics.median(values) if values else None,
                               "bestReturnPct": max(values) if values else None, "worstReturnPct": min(values) if values else None}
    excursions = {}
    for name in OUTCOME_EXCURSION_HORIZONS_MINUTES:
        evaluated = [record["excursions"][name] for record in records if record["excursions"][name]["status"] == OUTCOME_EVALUATED]
        mfes, maes = [x["mfePct"] for x in evaluated], [x["maePct"] for x in evaluated]
        excursions[name] = {"evaluatedCount": len(evaluated), "averageMfePct": statistics.mean(mfes) if mfes else None,
                            "medianMfePct": statistics.median(mfes) if mfes else None, "averageMaePct": statistics.mean(maes) if maes else None,
                            "medianMaePct": statistics.median(maes) if maes else None}
    status_performance = {status: historical_outcome_summary([r for r in records if r["initialSignalStatus"] == status])["horizons"] for status in ("WATCH", "CONFIRMED")}
    hits = sum(len(x.get("matchedResults", [])) for x in timeline if x.get("status") != "FAILED")
    candidate_observations = [
        item
        for row in timeline if row.get("status") == "COMPLETED"
        for item in row.get("candidateObservations", [])
        if isinstance(item, dict)
    ]
    long_eligible_hits = sum(
        isinstance(item.get("longEligibility"), dict)
        and item["longEligibility"].get("eligible") is True
        for item in candidate_observations
    )
    stage_totals = {
        field: round(sum(
            float(row.get("summary", {}).get(field) or 0)
            for row in timeline if row.get("status") == "COMPLETED"
        ), 3)
        for field in (
            "tickerStageDurationSeconds", "phase1StageDurationSeconds", "fundingStageDurationSeconds",
            "analysisStageDurationSeconds",
        )
    }
    if request_counts is None:
        request_counts = {field: sum(
            row.get("summary", {}).get("requestCounts", {}).get(field, 0)
            for row in timeline
        ) for field in REQUEST_COUNT_FIELDS}
    completed_rows = [row for row in timeline if row.get("status") == "COMPLETED"]
    funding_request_baseline = sum(
        int(row.get("summary", {}).get("volumeCandidateSymbols") or 0)
        for row in completed_rows
    )
    open_interest_request_baseline = sum(
        int(row.get("summary", {}).get("preOiEligibleSymbols") or 0)
        for row in completed_rows
    )
    expensive_request_baseline = (
        funding_request_baseline + open_interest_request_baseline
    )
    expensive_request_actual = sum(
        int(row.get("summary", {}).get("requestCounts", {}).get(
            "fundingRequestCount", 0
        ))
        + int(row.get("summary", {}).get("requestCounts", {}).get(
            "openInterestRequestCount", 0
        ))
        for row in completed_rows
    )
    request_reduction_pct = (
        (expensive_request_baseline - expensive_request_actual)
        / expensive_request_baseline * 100
        if expensive_request_baseline else None
    )
    snapshot_outcome_data = copy.deepcopy(
        snapshot_outcome_data or snapshot_outcome_summary([])
    )
    summary = {**batch_context.to_dict(),
            "modelMetadata": copy.deepcopy(model_metadata or build_model_metadata()),
            "processedPointCount": len(timeline)-failed_points, "failedPointCount": failed_points,
            "snapshotHitCount": hits, "uniqueLifecycleSignalCount": len(records), "duplicateSnapshotHitsSuppressed": max(0, hits-len(records)),
            "canonicalCandidateObservationCount": len(candidate_observations),
            "longEligibleObservationCount": long_eligible_hits,
            "longSuppressedObservationCount": (
                len(candidate_observations) - long_eligible_hits
            ),
            **event_summary, "openAtEndSignalCount": sum(r["lifecycleStatus"] == "ACTIVE_AT_RANGE_END" for r in records),
            "expiredSignalCount": sum(r["lifecycleStatus"] == "EXPIRED" for r in records),
            "completedOutcomeSignalCount": sum(r["outcomeTrackingStatus"] == "COMPLETED" for r in records),
            "pendingOutcomeSignalCount": sum(r["outcomeTrackingStatus"] == OUTCOME_PENDING for r in records),
            "initialWatchCount": sum(r["initialSignalStatus"] == "WATCH" for r in records), "initialConfirmedCount": sum(r["initialSignalStatus"] == "CONFIRMED" for r in records),
            "latestWatchCount": sum(r["latestSignalStatus"] == "WATCH" for r in records), "latestConfirmedCount": sum(r["latestSignalStatus"] == "CONFIRMED" for r in records),
            **metric_summary([r["initialScore"] for r in records], "InitialScore"), **metric_summary([r["highestScore"] for r in records], "HighestScore"),
            **stage_totals,
            "requestCounts": request_counts,
            "expensiveRequestBenchmark": {
                "completedPointCount": len(completed_rows),
                "fundingBaselineRequestCount": funding_request_baseline,
                "openInterestBaselineRequestCount": open_interest_request_baseline,
                "baselineRequestCount": expensive_request_baseline,
                "actualRequestCount": expensive_request_actual,
                "reductionPct": request_reduction_pct,
            },
            "snapshotOutcomes": snapshot_outcome_data,
            "horizons": horizon_stats, "excursions": excursions, "initialStatusPerformance": status_performance}
    if tp_sl_summary_data is not None:
        summary["tpSlSimulations"] = copy.deepcopy(tp_sl_summary_data)
    if candidate_variant_summary_data is not None:
        summary["candidateVariantSummary"] = copy.deepcopy(
            candidate_variant_summary_data
        )
    if quota_summary is not None:
        summary["apiQuota"] = copy.deepcopy(quota_summary)
    if parallel_execution is not None:
        summary["parallelExecution"] = copy.deepcopy(parallel_execution)
    if benchmark_scope is not None:
        summary["benchmarkScope"] = benchmark_scope
    return summary


def write_text_atomic(path, text_value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text_value, encoding="utf-8"); temporary.replace(path)


def write_text_atomic_chunks(path, chunks):
    """Atomically persist an iterable without joining it into one RAM string."""

    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        for chunk in chunks:
            handle.write(chunk)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    fsync_parent_directory(path)


def write_compact_json_file(
    path, value, *, payload_store, normalize_lifecycles=False,
):
    """Stream an already-compact JSON tree without a full copy/string peak."""

    if normalize_lifecycles:
        value = normalize_lifecycle_tree(value, payload_store)
    else:
        value = payload_store.compact_copy(value)
    payload_store.validate_compact_shape(value)
    encoder = json.JSONEncoder(ensure_ascii=False, indent=2)
    write_text_atomic_chunks(path, encoder.iterencode(value))


def write_compact_candidate_variant_artifacts(
    run_dir, result, *, common_filter_reference, payload_store,
):
    """Persist Stage-1 outputs compactly without changing its frozen engine."""

    compact_result = dict(result)
    compact_result["timeline"] = [
        payload_store.compact_copy(normalize_lifecycle_tree(row, payload_store))
        for row in result.get("timeline", [])
    ]
    compact_result["histories"] = {
        variant_id: payload_store.compact_copy(
            normalize_lifecycle_tree(history, payload_store)
        )
        for variant_id, history in result.get("histories", {}).items()
    }
    write_candidate_variant_artifacts(
        run_dir,
        compact_result,
        common_filter_reference=common_filter_reference,
    )


def write_compact_candidate_variant_evaluation_artifacts(
    run_dir, source_bundle, evaluated_histories, *, payload_store,
):
    """Persist evaluation output refs while preserving frozen Stage-1 code."""

    compact_histories = {
        variant_id: payload_store.compact_copy(history)
        for variant_id, history in evaluated_histories.items()
    }
    summary = write_candidate_variant_evaluation_artifacts(
        run_dir, source_bundle, compact_histories,
    )
    payload_store.checkpoint_manifest()
    return summary


def format_duration(seconds):
    if seconds is None:
        return "hesaplanıyor"
    seconds = max(0, int(round(seconds)))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if seconds or not parts:
        parts.append(f"{seconds}s")
    return " ".join(parts)


def batch_lock_path():
    return BACKTEST_RUNS_PATH / ".batch.lock"


def process_is_running(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except (ProcessLookupError, ValueError, TypeError):
        return False


def acquire_batch_lock(run_id):
    BACKTEST_RUNS_PATH.mkdir(parents=True, exist_ok=True)
    lock_path = batch_lock_path()
    for _ in range(2):
        try:
            descriptor = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            try:
                existing = load_json_file(lock_path, {})
            except RuntimeError:
                existing = {}
            if process_is_running(existing.get("pid")):
                raise RuntimeError(
                    f"Başka bir batch çalışıyor (PID {existing.get('pid')}): {lock_path}"
                )
            try:
                lock_path.unlink()
            except FileNotFoundError:
                pass
            print(
                f"[lock] Stale batch lock temizlendi: PID {existing.get('pid')}",
                flush=True,
            )
            continue
        payload = {
            "pid": os.getpid(),
            "startedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "command": " ".join(sys.argv),
            "runId": run_id,
        }
        with os.fdopen(descriptor, "w", encoding="utf-8") as lock_file:
            json.dump(payload, lock_file, ensure_ascii=False, indent=2)
        return lock_path
    raise RuntimeError(f"Batch lock alınamadı: {lock_path}")


def release_batch_lock(lock_path):
    if lock_path is None:
        return
    try:
        lock_data = load_json_file(lock_path, {})
        if lock_data.get("pid") == os.getpid():
            lock_path.unlink()
    except (FileNotFoundError, RuntimeError):
        pass


def batch_run_base_name(batch_context):
    return (
        f"{batch_context.effective_times_utc[0].strftime('%Y-%m-%dT%H-%M-%SZ')}__"
        f"{batch_context.effective_times_utc[-1].strftime('%Y-%m-%dT%H-%M-%SZ')}__"
        f"{batch_context.step_minutes}m"
    )


def create_batch_run_directory(batch_context):
    base = batch_run_base_name(batch_context)
    run_dir = BACKTEST_RUNS_PATH / base
    index = 0
    while run_dir.exists():
        index += 1
        run_dir = BACKTEST_RUNS_PATH / f"{base}__run-{index:03d}"
    run_dir.mkdir()
    return run_dir


def read_timeline(path, *, hydrate=True, payload_store=None):
    path = Path(path)
    if not artifact_exists(path):
        return []
    rows = []
    try:
        with open_artifact_text(path) as handle:
            for line in handle:
                if line.strip():
                    rows.append(json.loads(line))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"timeline.jsonl okunamadı: {error}") from error
    times = [row.get("effectiveTimeUtc") for row in rows]
    if len(times) != len(set(times)):
        raise RuntimeError("timeline.jsonl aynı effective time değerini birden fazla içeriyor.")
    if payload_store is not None:
        for row in rows:
            payload_store.validate_references(row)
        if hydrate:
            rows = [
                materialize_lifecycle_tree(
                    payload_store.hydrate_copy(row), payload_store, mode="FULL"
                )
                for row in rows
            ]
    return rows


def write_timeline_checkpoint(run_dir, timeline, *, payload_store=None):
    ordered = sorted(timeline, key=lambda row: row["effectiveTimeUtc"])
    def chunks():
        for row in ordered:
            durable = (
                payload_store.compact_copy(
                    normalize_lifecycle_tree(row, payload_store)
                )
                if payload_store is not None else row
            )
            yield json.dumps(durable, ensure_ascii=False) + "\n"

    write_text_atomic_chunks(
        run_dir / "timeline.jsonl",
        chunks(),
    )
    if payload_store is not None:
        payload_store.checkpoint_manifest(observed_point_count=len(ordered))


def write_role_policy_artifacts(
    run_dir, episodes, *, evaluated_episodes=None, validation_report=None,
    payload_store=None,
):
    """Atomically persist decision-neutral policy observation artifacts."""
    ordered = sorted(
        (
            payload_store.compact_copy(item)
            if payload_store is not None else copy.deepcopy(item)
            for item in episodes
        ),
        key=lambda item: (
            int(item.get("signalTimeMs") or 0),
            str(item.get("symbol") or ""),
            str(item.get("policyEpisodeId") or ""),
        ),
    )
    observations = []
    for episode in ordered:
        for event in episode.get("counterfactualPolicyPathEvents", []):
            observations.append({
                "policyEpisodeId": episode.get("policyEpisodeId"),
                "marketEpisodeId": episode.get("marketEpisodeId"),
                "candidateObservationId": episode.get("candidateObservationId"),
                "symbol": episode.get("symbol"),
                **copy.deepcopy(event),
            })
    write_text_atomic(
        Path(run_dir) / "role_policy_observations.jsonl",
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in observations),
    )
    write_text_atomic(
        Path(run_dir) / "role_policy_episodes.jsonl",
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in ordered),
    )
    if evaluated_episodes is not None:
        write_text_atomic(
            Path(run_dir) / "role_policy_counterfactual_outcomes.jsonl",
            "".join(
                json.dumps(item, ensure_ascii=False) + "\n"
                for item in evaluated_episodes
            ),
        )
    if validation_report is not None:
        report = copy.deepcopy(validation_report)
        report.update(role_policy_validation_identity())
        if payload_store is not None:
            report = payload_store.compact_copy(report)
        write_json_file(
            Path(run_dir) / "role_policy_validation.json",
            report,
        )
    if payload_store is not None:
        payload_store.checkpoint_manifest()


def write_market_structure_memory_research_artifact(
    run_dir, timeline, *, lifecycle_history=None, payload_store=None,
):
    """Persist one causal signal-time research row per lifecycle."""
    def research_payload(container):
        if not isinstance(container, dict):
            return None
        inline = container.get("marketStructureResearch")
        if isinstance(inline, dict):
            return inline
        ref = container.get("marketStructureResearchRef")
        if payload_store is not None and isinstance(ref, dict):
            value = payload_store.resolve(ref)
            return value if isinstance(value, dict) else None
        return None

    def lifecycle_items():
        lifecycle_records = (
            lifecycle_history.get("signals", [])
            if isinstance(lifecycle_history, dict) else []
        )
        for record in sorted(
            (item for item in lifecycle_records if isinstance(item, dict)),
            key=lambda item: (
                int(item.get("signalTimeMs") or 0), str(item.get("signalId"))
            ),
        ):
            research = research_payload(record.get("initialSnapshot"))
            if research is None:
                continue
            yield {
                "signalId": record.get("signalId"),
                "symbol": record.get("symbol"),
                "signalTimeMs": record.get("signalTimeMs"),
                "signalPrice": record.get("signalPrice"),
                "marketStructureResearch": research,
            }

    def timeline_items():
        seen_lifecycles = set()
        for row in sorted(timeline, key=lambda value: value["effectiveTimeUtc"]):
            items = (
                row.get("lifecycleResults")
                if isinstance(row.get("lifecycleResults"), list)
                else row.get("matchedResults", [])
            )
            for position, item in enumerate(items):
                if not isinstance(item, dict):
                    continue
                research = research_payload(item)
                if research is None:
                    continue
                if item.get("signalId") is not None:
                    lifecycle_key = ("SIGNAL", str(item["signalId"]))
                else:
                    lifecycle_key = (
                        "OBSERVATION", row.get("effectiveTimeUtc"),
                        item.get("symbol"), position,
                    )
                if lifecycle_key in seen_lifecycles:
                    continue
                seen_lifecycles.add(lifecycle_key)
                output = dict(item)
                output.pop("marketStructureResearchRef", None)
                output["marketStructureResearch"] = research
                yield output

    source = iter(lifecycle_items())
    first = next(source, None)
    if first is None:
        source = iter(timeline_items())
        first = next(source, None)
    if first is None:
        return None

    def all_items():
        yield first
        yield from source

    artifact_path = run_dir / "market_structure_memory_research.csv"
    write_text_atomic_chunks(
        artifact_path,
        iter_market_structure_memory_research_csv(all_items()),
    )
    if payload_store is not None:
        payload_store.checkpoint_manifest()
    return artifact_path


def write_market_structure_validation_artifacts(
    run_dir, lifecycle_history, *, first_touch_results=(),
    first_touch_source_error=None,
):
    """Persist fixed Stage-36 cohort tables when research lifecycles exist."""

    validation = build_market_structure_validation(
        lifecycle_history,
        first_touch_results=first_touch_results,
        first_touch_source_error=first_touch_source_error,
    )
    if validation is None:
        return None
    json_path = run_dir / "market_structure_validation.json"
    macro_path = run_dir / "market_structure_macro_validation.csv"
    role_path = run_dir / "market_structure_role_validation.csv"
    hypothesis_path = run_dir / "market_structure_hypothesis_validation.csv"
    write_json_file(json_path, validation)
    write_text_atomic(
        macro_path,
        validation_csv(validation["macroRows"], MACRO_VALIDATION_COLUMNS),
    )
    write_text_atomic(
        role_path,
        validation_csv(validation["roleRows"], ROLE_VALIDATION_COLUMNS),
    )
    write_text_atomic(
        hypothesis_path,
        validation_csv(
            validation["hypothesisRows"], HYPOTHESIS_VALIDATION_COLUMNS,
        ),
    )
    return {
        "json": json_path,
        "macroCsv": macro_path,
        "roleCsv": role_path,
        "hypothesisCsv": hypothesis_path,
        "researchLifecycleN": validation["researchLifecycleN"],
        "downsideDefinitionStatus": validation["downsideDefinition"]["status"],
        "firstTouchSourceStatus": validation["firstTouchSourceStatus"],
    }


def _ensure_long_entry_contract(candidate):
    """Normalize legacy timeline rows without silently applying PROD-4."""
    output = copy.deepcopy(candidate)
    if not isinstance(output.get("longEligibility"), dict):
        output.update({
            "longEligibility": {
                "consumerScope": "LONG_ENTRY_ONLY",
                "applicable": False,
                "eligible": True,
                "decision": "PASS_THROUGH",
                "rejectedBy": [],
                "rejectionReasons": ["LEGACY_OBSERVATION_PRE_PROD4"],
                "manifestVersion": None,
                "manifestHash": None,
            },
            "candidateVisibility": {
                "rawCandidate": True,
                "longSignalVisible": True,
                "researchVisible": True,
                "reverseShortVisible": True,
            },
            "longSuppressionContext": {
                "wasLongFiltered": False,
                "filteredByProd4": False,
                "filteredByRolePolicy": False,
                "filtersTriggered": [],
            },
        })
    return output


def rebuild_batch_lifecycle(timeline):
    state, history = {}, {"signals": []}
    for row in sorted(timeline, key=lambda item: item["effectiveTimeUtc"]):
        if row.get("status") != "COMPLETED":
            row.setdefault("views", build_long_entry_views([]))
            row.setdefault("lifecycleResults", [])
            row.setdefault("lifecycleEvents", [])
            row.setdefault("candidateObservations", [])
            continue
        point = datetime.fromisoformat(row["effectiveTimeUtc"])
        raw_results = row.get("matchedResults", [])
        # This additive contract references the untouched matchedResults array.
        # LONG suppression cannot alter canonical or reverse-short membership.
        row["views"] = build_long_entry_views(raw_results)
        lifecycle_results = copy.deepcopy(raw_results)
        events = apply_lifecycle_step(
            state, history, lifecycle_results, point, set(row.get("uncertainSymbols", [])),
            continuity_grace_steps=BATCH_CONTINUITY_GRACE_STEPS,
            model_metadata_ref=row.get("modelMetadataRef"),
        )
        row["lifecycleResults"] = lifecycle_results
        row["lifecycleEvents"] = events
        lifecycle_by_symbol = {
            item.get("symbol"): item for item in lifecycle_results
            if isinstance(item, dict)
        }
        row["candidateObservations"] = [
            build_candidate_observation(
                _ensure_long_entry_contract(item),
                canonical_lifecycle=lifecycle_by_symbol.get(item.get("symbol")),
            )
            for item in raw_results if isinstance(item, dict)
        ]
    # Additive branch only.  Canonical lifecycle/history above remains the
    # post-entry and reverse-short source universe.
    rebuild_long_lifecycles(
        timeline, continuity_grace_steps=BATCH_CONTINUITY_GRACE_STEPS
    )
    return state, history


def empty_historical_outcome_summary(history):
    return historical_outcome_summary(history.get("signals", []))


def build_batch_progress(run_id, status, batch_context, timeline, current_index,
                         current_time, elapsed, successful_durations,
                         previous_elapsed=0, previous_successful_duration_total=0,
                         previous_successful_point_count=0,
                         retry_failed_points=False, request_counts=None):
    processed = sum(row.get("status") == "COMPLETED" for row in timeline)
    failed = sum(row.get("status") == "FAILED" for row in timeline)
    successful_total = previous_successful_duration_total + sum(successful_durations)
    successful_count = previous_successful_point_count + len(successful_durations)
    average = successful_total / successful_count if successful_count else None
    remaining = max(
        0,
        len(batch_context.effective_times_utc)
        - processed
        - (0 if retry_failed_points else failed),
    )
    completed_rows = [row for row in timeline if row.get("status") == "COMPLETED"]
    latest = completed_rows[-1] if completed_rows else {}
    latest_summary = latest.get("summary", {})
    return {
        "runId": run_id, "status": status,
        "pointCount": len(batch_context.effective_times_utc),
        "processedPointCount": processed, "failedPointCount": failed,
        "currentPointIndex": current_index,
        "currentEffectiveTimeUtc": current_time,
        "previousElapsedSeconds": round(previous_elapsed, 3),
        "elapsedSeconds": round(elapsed, 3),
        "lastPointDurationSeconds": round(successful_durations[-1], 3) if successful_durations else None,
        "averagePointDurationSeconds": round(average, 3) if average is not None else None,
        "successfulPointDurationTotalSeconds": round(successful_total, 3),
        "successfulPointDurationCount": successful_count,
        "estimatedRemainingSeconds": round(average * remaining, 3) if average is not None else None,
        "tickerStageDurationSeconds": latest_summary.get("tickerStageDurationSeconds"),
        "phase1StageDurationSeconds": latest_summary.get("phase1StageDurationSeconds"),
        "fundingStageDurationSeconds": latest_summary.get("fundingStageDurationSeconds"),
        "analysisStageDurationSeconds": latest_summary.get("analysisStageDurationSeconds"),
        "scanDurationSeconds": latest.get("scanDurationSeconds"),
        "lifecycleRebuildDurationSeconds": latest.get(
            "lifecycleRebuildDurationSeconds"
        ),
        "snapshotRebuildDurationSeconds": latest.get(
            "snapshotRebuildDurationSeconds"
        ),
        "tpSlRebuildDurationSeconds": latest.get(
            "tpSlRebuildDurationSeconds"
        ),
        "checkpointDurationSeconds": latest.get(
            "checkpointDurationSeconds"
        ),
        "postPointProcessingDurationSeconds": latest.get(
            "postPointProcessingDurationSeconds"
        ),
        "pointWallDurationSeconds": latest.get(
            "pointWallDurationSeconds"
        ),
        "pointDurationMetric": "POINT_WALL_DURATION_SECONDS",
        "requestCounts": request_counts or {field: 0 for field in REQUEST_COUNT_FIELDS},
        "updatedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def batch_metadata(batch_context, run_dir, run_started, status, timeline,
                   worker_config, previous=None, request_counts=None, *,
                   parallel_config=None, quota_mode=None, telemetry_mode=None,
                   benchmark_scope=None, profile_controller=None,
                   quota_summary=None, pareto_selection_enabled=True,
                   post_entry_workers_source=None, dataset_id=None,
                   dataset_role=None):
    previous = previous or {}
    processed = sum(row.get("status") == "COMPLETED" for row in timeline)
    failed = sum(row.get("status") == "FAILED" for row in timeline)
    data = {
        **batch_context.to_dict(), "runId": run_dir.name,
        "modelMetadata": copy.deepcopy(
            previous.get("modelMetadata") or build_model_metadata()
        ),
        "processedPointCount": processed, "failedPointCount": failed,
        "continuityGraceSteps": BATCH_CONTINUITY_GRACE_STEPS,
        "serverTimeAtRunUtc": datetime.fromtimestamp(
            batch_context.server_time_ms / 1000, timezone.utc
        ).isoformat(timespec="seconds"),
        "runStartedAtUtc": previous.get("runStartedAtUtc", run_started.isoformat(timespec="seconds")),
        "runCompletedAtUtc": (
            datetime.now(timezone.utc).isoformat(timespec="seconds")
            if status in {
                RUN_STATUS_COMPLETED, "PARTIAL", "FAILED", "INTERRUPTED",
                RUN_STATUS_FINALIZATION_FAILED,
            } else None
        ),
        "status": status,
        "datasetId": (
            dataset_id or previous.get("datasetId") or
            f"{batch_context.effective_times_utc[0].isoformat()}__"
            f"{batch_context.effective_times_utc[-1].isoformat()}__"
            f"{batch_context.step_minutes}m"
        ),
        "datasetRole": dataset_role or previous.get("datasetRole") or "UNSPECIFIED",
        "resumeCount": previous.get("resumeCount", 0),
        "lastResumedAtUtc": previous.get("lastResumedAtUtc"),
        "historicalUniversePolicy": "CURRENT_CATALOG_FILTERED_BY_LISTING_DATES",
        "outcomePolicy": "FUTURE_DATA_USED_ONLY_AFTER_SIGNAL_GENERATION",
        "artifactStorage": artifact_storage_contract(),
        "artifactCatalog": artifact_catalog_contract(),
        "runStorage": {
            "schemaVersion": RUN_STORAGE_SCHEMA_VERSION,
            "timelineJournal": TIMELINE_JOURNAL_FILENAME,
            "checkpointMetricsJournal": TIMELINE_METRICS_FILENAME,
            "timelineMaterializedView": "timeline.jsonl",
            "lifecycleStorageSchemaVersion": LIFECYCLE_STORAGE_SCHEMA_VERSION,
            "legacyRunResumeSupported": False,
            "legacyRunEvaluationSourceSupported": False,
            "authoritativePointSource": TIMELINE_JOURNAL_FILENAME,
        },
        "localRejectionPolicy": "DEFINITIVE_BEFORE_EXTERNAL_OI",
        "filters": scan_filters(),
        **worker_config.to_dict(),
        "endpointConcurrency": {
            "klines": KLINE_CONCURRENCY, "funding": FUNDING_CONCURRENCY,
            "openInterest": OI_CONCURRENCY, "spot": SPOT_CONCURRENCY,
        },
        "requestCounts": request_counts or {field: 0 for field in REQUEST_COUNT_FIELDS},
        "stage20Version": STAGE20_VERSION,
        "apiQuotaTelemetryVersion": API_QUOTA_TELEMETRY_VERSION,
        "parallelProfileVersion": PARALLEL_PROFILE_VERSION,
        "quotaBenchmarkVersion": QUOTA_BENCHMARK_VERSION,
        "pointTimingContract": {
            "pointDurationSeconds": "LEGACY_PRE_POSTPROCESSING_DURATION",
            "scanDurationSeconds": "RUN_HISTORICAL_SNAPSHOT_ONLY",
            "pointWallDurationSeconds": (
                "POINT_START_TO_CORE_PER_POINT_CHECKPOINT_COMPLETE"
            ),
            "etaMetric": "POINT_WALL_DURATION_SECONDS",
            "timingMetadataFlushExcluded": True,
        },
        "longEntryArtifacts": {
            "canonicalCandidateObservationVersion": (
                CANDIDATE_OBSERVATION_VERSION
            ),
            "prod4ManifestVersion": PROD_4_FILTER_MANIFEST_VERSION,
            "prod4ManifestHash": PROD_4_FILTER_MANIFEST_HASH,
            "prod4EnforcementSwitchVersion": (
                PROD_4_ENFORCEMENT_SWITCH_VERSION
            ),
            "prod4EnforcementEnabled": (
                PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED
            ),
            "longEligibilityVersion": LONG_ELIGIBILITY_VERSION,
            "longLifecycleVersion": LONG_LIFECYCLE_VERSION,
            "longEntryViewsVersion": LONG_ENTRY_VIEWS_VERSION,
            "longEntryViewsManifestHash": LONG_ENTRY_VIEWS_MANIFEST_HASH,
            "timelineViewsField": "timeline.jsonl[*].views",
            "timelineRawResultsField": "timeline.jsonl[*].matchedResults",
            "timelineLongLifecycleResultsField": (
                "timeline.jsonl[*].longLifecycleResults"
            ),
            "longLifecycleHistory": LONG_LIFECYCLE_HISTORY_FILENAME,
            "rolePolicyObservations": "role_policy_observations.jsonl",
            "rolePolicyEpisodes": "role_policy_episodes.jsonl",
            "rolePolicyCounterfactualOutcomes": (
                "role_policy_counterfactual_outcomes.jsonl"
            ),
            "rolePolicyValidation": "role_policy_validation.json",
            "canonicalOutcomeTrackingUnchanged": True,
            "reverseShortSourceUniverseUnchanged": True,
        },
    }
    model_metadata = data["modelMetadata"]
    data.update({
        "codeCommitSha": model_metadata.get("codeCommitSha"),
        "workingTreeDirty": model_metadata.get("workingTreeDirty"),
        "codeSourceHash": model_metadata.get("codeSourceHash"),
        "codeLineageStatus": model_metadata.get("codeLineageStatus"),
        "configHash": model_metadata.get("configHash"),
        "featureContractVersion": model_metadata.get("featureContractVersion"),
        "engineVersion": model_metadata.get("modelVersion"),
        "schemaVersion": model_metadata.get("schemaVersion"),
        "marketStructureEngineVersion": model_metadata.get("marketStructureEngineVersion"),
        "marketStructureSchemaVersion": model_metadata.get("marketStructureSchemaVersion"),
        "marketStructureResearchVersion": model_metadata.get(
            "marketStructureResearchVersion"
        ),
        "marketStructureResearchConfigHash": model_metadata.get(
            "marketStructureResearchConfigHash"
        ),
        "marketStructureResearchFeatureFlags": copy.deepcopy(
            model_metadata.get("marketStructureResearchFeatureFlags")
        ),
        "historicalContextVersion": model_metadata.get("historicalContextVersion"),
        "macroStructureMemoryVersion": model_metadata.get(
            "macroStructureMemoryVersion"
        ),
        "roleLifecycleVersion": model_metadata.get("roleLifecycleVersion"),
        "recentStructureLookbackDays": model_metadata.get(
            "recentStructureLookbackDays"
        ),
        "macro1hMaxLookbackDays": model_metadata.get("macro1hMaxLookbackDays"),
        "macro4hHistoryPolicy": model_metadata.get("macro4hHistoryPolicy"),
        "historicalMinCoverageDays": model_metadata.get(
            "historicalMinCoverageDays"
        ),
        "macroQualificationVersion": model_metadata.get(
            "macroQualificationVersion"
        ),
    })
    data["candidateVariantEngine"] = build_candidate_variant_manifest(
        data.get("modelMetadata", {}).get("configHash")
    )
    if pareto_selection_enabled:
        data["paretoSelectionEngineVersion"] = PARETO_SELECTION_ENGINE_VERSION
        data["paretoSelectionConfigHash"] = pareto_selection_config_hash()
    if parallel_config is not None:
        data["parallelExecution"] = parallel_config.to_dict()
        data.update({
            "tickerWorkers": parallel_config.ticker_workers,
            "fundingWorkers": parallel_config.funding_workers,
            "analysisWorkers": parallel_config.phase2_workers,
            "postEntryWorkers": parallel_config.post_entry_workers,
        })
        data["endpointConcurrency"] = {
            "klines": parallel_config.kline_concurrency,
            "funding": parallel_config.funding_concurrency,
            "openInterest": parallel_config.oi_concurrency,
            "spot": parallel_config.spot_concurrency,
        }
        data["stage20EndpointConcurrency"] = {
            **data["endpointConcurrency"],
            "outcomeKlines": parallel_config.outcome_kline_concurrency,
        }
        if post_entry_workers_source is not None:
            data["postEntryWorkersSource"] = post_entry_workers_source
            data["parallelExecution"][
                "postEntryWorkersSource"
            ] = post_entry_workers_source
    if quota_mode is not None:
        data["quotaMode"] = quota_mode
    if telemetry_mode is not None:
        data["telemetryMode"] = telemetry_mode
    if benchmark_scope is not None:
        data["benchmarkScope"] = benchmark_scope
    if profile_controller is not None:
        data["profileController"] = copy.deepcopy(profile_controller)
    if quota_summary is not None:
        data["apiQuotaSummary"] = copy.deepcopy(quota_summary)
    if "firstTouch1mEnabled" in previous:
        data["firstTouch1mEnabled"] = previous["firstTouch1mEnabled"]
    if isinstance(previous.get("finalization"), dict):
        data["finalization"] = copy.deepcopy(previous["finalization"])
    return data


def run_post_entry_stage5_artifacts(run_dir):
    """Build causal Stage-5 artifacts after Stage-4 is durable."""
    # Deferred import avoids the adapter's intentional import of this module
    # creating a module-initialization cycle.
    from post_entry_phase_adapter import MainMarketPhaseReplayAdapter
    from post_entry_research.derived import run_post_entry_derived_pass

    return run_post_entry_derived_pass(
        run_dir=run_dir,
        phase_adapter=MainMarketPhaseReplayAdapter(),
        rebuild=True,
    )


def run_post_entry_phase4_v1_micro_artifacts(
    run_dir, *, as_of_time_ms, reuse_first_touch_1m=False,
):
    """Build frozen Stage5 V1 first-touch attestation then exact 15-row 1m bursts."""
    trigger_summary = run_v1_trigger_projection(run_dir)
    provider = get_v1_micro_1m_klines
    if reuse_first_touch_1m:
        from post_entry_research.first_touch_1m import FirstTouch1mCandleSource

        provider = FirstTouch1mCandleSource(run_dir, provider)
    micro_summary = run_v1_micro_1m_artifacts(
        run_dir, provider=provider, as_of_time_ms=as_of_time_ms,
    )
    return {"triggerSummary": trigger_summary, "microSummary": micro_summary}


def run_post_entry_phase5_v1_execution_labels(run_dir):
    """Build Y-only frozen static PeakLock50 labels from materialized Phase4/5m sources."""
    return run_v1_micro_execution_label_artifacts(run_dir)


def run_phase8_genesis_sr_provenance_artifacts(run_dir):
    """Build provenance-only Genesis/SR bindings from validated durable sources."""
    return run_structural_provenance_artifacts(run_dir)


def run_phase11_quality_missingness_attestation(run_dir):
    """Attest source-native quality/missingness without rebuilding any source."""
    return run_phase11_quality_attestation_artifacts(run_dir)


def run_pre_entry_market_context_artifacts(run_dir):
    """Build canonical market context; promote Genesis overlays only for frozen roles."""
    from market_breadth import run_analysis

    run_dir = Path(run_dir)
    run_metadata = load_json_file(run_dir / "run_metadata.json", {})
    dataset_role = str(run_metadata.get("datasetRole") or "").upper()
    should_promote = dataset_role in PRE_ENTRY_CONTEXT_DATASET_ROLES
    result = run_analysis(
        run_dir,
        registry_path=BASE_DIR / "historical_universe_registry.json",
        shared_cache_dir=BASE_DIR / "historical_series_cache",
        enable_pre_entry_binding=should_promote,
    )
    manifest = result["manifest"]
    if manifest.get("status") not in {"COMPLETE", "PARTIAL"}:
        raise RuntimeError("PRE_ENTRY_MARKET_CONTEXT tamamlanmadı.")
    enriched_lifecycle_path = (
        run_dir / "research_market_context" /
        "lifecycle_history_pre_entry_context.json"
    )
    if should_promote:
        if not enriched_lifecycle_path.exists():
            raise RuntimeError("Enriched lifecycle pre-entry artifact bulunamadı.")
        enriched_lifecycle = load_json_file(enriched_lifecycle_path, None)
        if not isinstance(enriched_lifecycle, dict):
            raise RuntimeError("Enriched lifecycle pre-entry artifact geçersiz.")
        # Preserve the frozen Genesis binding rule. Canonical market-context
        # telemetry is now generated for every completed research run, but only
        # preregistered roles may promote the enriched lifecycle overlay.
        write_json_file(run_dir / "lifecycle_history.json", enriched_lifecycle)
    else:
        forbidden_binding_artifacts = (
            "candidate_context_features.jsonl",
            "candidate_context_features.csv",
            "hypothesis_summary.json",
            "lifecycle_history_pre_entry_context.json",
        )
        leaked = [
            name for name in forbidden_binding_artifacts
            if (run_dir / "research_market_context" / name).exists()
        ]
        if leaked:
            raise RuntimeError(
                "Telemetry-only dataset role produced pre-entry binding artifacts: "
                + ", ".join(leaked)
            )
    return {
        "status": manifest["status"],
        "analysisVersion": manifest.get("analysisVersion"),
        "canonicalMarketContextSchemaVersion": manifest.get(
            "canonicalMarketContextSchemaVersion"
        ),
        "candidateCount": manifest.get("candidateCount"),
        "preEntryContextBoundLifecycleCount": manifest.get(
            "preEntryContextBoundLifecycleCount"
        ),
        "preEntryBindingEnabled": manifest.get("preEntryBindingEnabled"),
        "canonicalLifecyclePromoted": should_promote,
        "datasetRole": dataset_role or None,
        "marketContextRequestCount": manifest.get("marketContextRequestCount"),
        "cacheHitCount": manifest.get("cacheHitCount"),
        "cacheMissCount": manifest.get("cacheMissCount"),
        "universeRegistry": copy.deepcopy(manifest.get("universeRegistry")),
    }


def run_post_entry_stage6_artifacts(run_dir, *, canonical_outcome_required=False):
    """Build Stage-6 future labels and, on canonical completed runs, Phase-3 outcomes."""
    from post_entry_research.future_labels import (
        run_canonical_lifecycle_outcome_pass,
        run_post_entry_future_label_pass,
    )

    legacy_summary = run_post_entry_future_label_pass(run_dir=run_dir, rebuild=True)
    if not canonical_outcome_required:
        return legacy_summary
    canonical_summary = run_canonical_lifecycle_outcome_pass(run_dir=run_dir, rebuild=True)
    return {**legacy_summary, "canonicalOutcomeSummary": canonical_summary}


def validate_post_entry_collection_completion(summary):
    """Require complete structural coverage before Stage 5/6 can finalize."""
    if not isinstance(summary, dict):
        raise TypeError("Stage-4 collection summary dict olmalıdır.")
    fields = (
        "trackerCount", "completedTrackerCount", "incompleteTrackerCount",
        "activeTrackerCount", "plannedSnapshotCount", "writtenSnapshotCount",
    )
    values = {}
    for field in fields:
        value = summary.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise TypeError(
                f"Stage-4 collection summary {field} non-negative int olmalıdır."
            )
        values[field] = value
    coverage_complete = (
        values["completedTrackerCount"] == values["trackerCount"]
        and values["incompleteTrackerCount"] == 0
        and values["activeTrackerCount"] == 0
        and values["writtenSnapshotCount"] == values["plannedSnapshotCount"]
    )
    if not coverage_complete:
        raise RuntimeError(
            "POST_ENTRY_STAGE_4 coverage tamamlanmadı: "
            f"trackers={values['trackerCount']}, "
            f"completed={values['completedTrackerCount']}, "
            f"incomplete={values['incompleteTrackerCount']}, "
            f"active={values['activeTrackerCount']}, "
            f"written={values['writtenSnapshotCount']}/"
            f"{values['plannedSnapshotCount']}"
        )
    return summary


def post_entry_stage4_resume_required(metadata):
    """Return whether an existing run already committed to the Stage-4 chain."""
    if not isinstance(metadata, dict):
        return False
    finalization = metadata.get("finalization")
    if not isinstance(finalization, dict):
        return False
    stages = finalization.get("stages")
    if not isinstance(stages, dict):
        return False
    return isinstance(stages.get("POST_ENTRY_STAGE_4"), dict)


def persist_batch_finalization_state(
    run_dir, metadata, progress, *, run_status, stage=None,
    stage_status=None, result=None, error=None, duration_seconds=None,
):
    """Persist crash-visible finalization state to both canonical run files."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    finalization = metadata.setdefault("finalization", {
        "contractVersion": FINALIZATION_CONTRACT_VERSION,
        "status": RUN_STATUS_FINALIZING,
        "currentStage": None,
        "stages": {},
        "startedAtUtc": now,
        "completedAtUtc": None,
    })
    finalization["status"] = run_status
    finalization["currentStage"] = stage
    if run_status == RUN_STATUS_FINALIZING:
        finalization["completedAtUtc"] = None
    if stage is not None and stage_status is not None:
        stage_record = finalization["stages"].setdefault(stage, {})
        stage_record["status"] = stage_status
        if stage_status == "RUNNING":
            stage_record["startedAtUtc"] = now
            stage_record.pop("completedAtUtc", None)
            stage_record.pop("error", None)
            stage_record.pop("result", None)
        elif stage_status == "COMPLETED":
            stage_record["completedAtUtc"] = now
            if isinstance(duration_seconds, (int, float)):
                stage_record["durationSeconds"] = round(
                    max(0.0, float(duration_seconds)), 6
                )
            if result is not None:
                stage_record["result"] = json.loads(json.dumps(
                    result, ensure_ascii=False, sort_keys=True,
                    allow_nan=False, default=str,
                ))
        elif stage_status in {"FAILED", "INTERRUPTED"}:
            stage_record["completedAtUtc"] = now
            stage_record["error"] = copy.deepcopy(error)
            if isinstance(duration_seconds, (int, float)):
                stage_record["durationSeconds"] = round(
                    max(0.0, float(duration_seconds)), 6
                )
    if run_status == RUN_STATUS_COMPLETED:
        finalization["currentStage"] = None
        finalization["completedAtUtc"] = now
        metadata["runCompletedAtUtc"] = now
    elif run_status in {RUN_STATUS_FINALIZATION_FAILED, "INTERRUPTED"}:
        finalization["completedAtUtc"] = now
        metadata["runCompletedAtUtc"] = now
    else:
        metadata["runCompletedAtUtc"] = None
    metadata["status"] = run_status
    progress["status"] = run_status
    progress["updatedAtUtc"] = now
    progress["finalization"] = copy.deepcopy(finalization)
    write_json_file(Path(run_dir) / "run_metadata.json", metadata)
    write_json_file(Path(run_dir) / "progress.json", progress)


def execute_batch_finalization_stage(
    run_dir, metadata, progress, stage, callback,
):
    """Run one idempotent finalization stage with durable failure evidence."""
    persist_batch_finalization_state(
        run_dir, metadata, progress,
        run_status=RUN_STATUS_FINALIZING,
        stage=stage, stage_status="RUNNING",
    )
    stage_started_monotonic = time.monotonic()
    try:
        result = callback()
    except KeyboardInterrupt as exc:
        duration_seconds = time.monotonic() - stage_started_monotonic
        persist_batch_finalization_state(
            run_dir, metadata, progress,
            run_status="INTERRUPTED", stage=stage,
            stage_status="INTERRUPTED",
            error={"type": type(exc).__name__, "message": str(exc)},
            duration_seconds=duration_seconds,
        )
        raise
    except Exception as exc:
        duration_seconds = time.monotonic() - stage_started_monotonic
        persist_batch_finalization_state(
            run_dir, metadata, progress,
            run_status=RUN_STATUS_FINALIZATION_FAILED, stage=stage,
            stage_status="FAILED",
            error={"type": type(exc).__name__, "message": str(exc)},
            duration_seconds=duration_seconds,
        )
        raise
    duration_seconds = time.monotonic() - stage_started_monotonic
    persist_batch_finalization_state(
        run_dir, metadata, progress,
        run_status=RUN_STATUS_FINALIZING,
        stage=stage, stage_status="COMPLETED", result=result,
        duration_seconds=duration_seconds,
    )
    return result


def load_batch_resume_context(run_dir, server_time_ms):
    run_dir = Path(run_dir).resolve()
    metadata = load_json_file(run_dir / "run_metadata.json", None)
    if not isinstance(metadata, dict):
        raise ValueError("Resume run_metadata.json dosyası bulunamadı.")
    if metadata.get("mode") != BATCH_HISTORICAL_MODE:
        raise ValueError("Yalnız BATCH_HISTORICAL run devam ettirilebilir.")
    if metadata.get("status") not in {
        RUN_STATUS_RUNNING, "INTERRUPTED", "PARTIAL", "FAILED", RUN_STATUS_FINALIZING,
        RUN_STATUS_FINALIZATION_FAILED,
    }:
        raise ValueError(
            "Yalnız RUNNING, INTERRUPTED, PARTIAL, FAILED, FINALIZING veya "
            "FINALIZATION_FAILED run devam ettirilebilir."
        )
    context = build_batch_analysis_context(
        metadata["requestedFromUtc"], metadata["requestedToUtc"],
        f"{metadata['stepMinutes']}m", metadata["timezone"], server_time_ms,
    )
    return context, run_dir, metadata


def evaluate_tp_sl_with_workers(record_sets, server_time_ms, max_workers):
    if int(max_workers) <= 1:
        return evaluate_tp_sl_simulation_sets(record_sets, server_time_ms)
    return evaluate_tp_sl_simulation_sets(
        record_sets, server_time_ms, max_workers=int(max_workers)
    )


def evaluate_historical_outcomes_with_workers(signals, server_time_ms, max_workers):
    if int(max_workers) <= 1:
        return evaluate_historical_outcomes(signals, server_time_ms)
    return evaluate_historical_outcomes(
        signals, server_time_ms, max_workers=int(max_workers)
    )


def run_batch_historical(
        batch_context, resume_directory=None, worker_config=None, *,
        enable_tp_sl=True, quota_mode=None, telemetry_mode=None,
        parallel_profile=None, profile_transition_points=PROFILE_TRANSITION_POINTS,
        benchmark_scope=None, enable_post_entry_collection=True,
        post_entry_workers=None, post_entry_cache_mode=None,
        post_entry_cache_attestation=None, dataset_id=None, dataset_role=None,
        enable_first_touch_1m=None):
    global ACTIVE_REQUEST_METRICS, ACTIVE_RATE_LIMIT_TELEMETRY
    global ACTIVE_ENDPOINT_LIMITERS, ACTIVE_PARALLEL_PROFILE_NAME
    global DISCOVERED_FUTURES_WEIGHT_LIMIT_1M, ACTIVE_HISTORICAL_CANDLE_CACHE

    if enable_first_touch_1m is not None and type(enable_first_touch_1m) is not bool:
        raise TypeError("enable_first_touch_1m bool veya None olmalıdır.")
    if enable_first_touch_1m and (
        not enable_post_entry_collection or not POST_ENTRY_CONFIG.enabled
        or benchmark_scope in {BENCHMARK_SCAN_ONLY, BENCHMARK_EVALUATION_ONLY}
    ):
        raise ValueError("1m First-TP/SL tam post-entry backtest gerektirir.")

    previous_historical_candle_cache = ACTIVE_HISTORICAL_CANDLE_CACHE
    quota_mode_explicit = quota_mode is not None
    telemetry_mode_explicit = telemetry_mode is not None
    benchmark_scope_explicit = benchmark_scope is not None
    parallel_profile_explicit = parallel_profile is not None
    post_entry_workers_explicit = post_entry_workers is not None
    post_entry_cache_mode_explicit = post_entry_cache_mode is not None
    post_entry_workers_source = (
        POST_ENTRY_WORKERS_SOURCE_CLI
        if post_entry_workers_explicit
        else POST_ENTRY_WORKERS_SOURCE_PROFILE
    )
    if post_entry_workers_explicit:
        parallel_config_with_post_entry_workers(
            profile_config("P0"), post_entry_workers
        )
    post_entry_cache_mode = normalize_post_entry_cache_mode(
        post_entry_cache_mode
    )
    if post_entry_cache_attestation is not None and post_entry_cache_mode != "safe":
        raise ValueError(
            "post-entry cache attestation yalnız safe modda kullanılabilir."
        )
    quota_mode = normalize_quota_mode(quota_mode or QUOTA_OBSERVE_ONLY)
    telemetry_mode = normalize_telemetry_mode(telemetry_mode or TELEMETRY_OFF)
    benchmark_scope = normalize_scope(benchmark_scope or BENCHMARK_FULL_RUN)
    if quota_mode == QUOTA_ADAPTIVE_PROBE and telemetry_mode == TELEMETRY_OFF:
        raise ValueError("Adaptive quota mode telemetry olmadan çalıştırılamaz.")
    if profile_transition_points != PROFILE_TRANSITION_POINTS:
        raise ValueError(
            f"Profil geçiş aralığı Stage 20 sözleşmesine göre tam olarak "
            f"{PROFILE_TRANSITION_POINTS} tamamlanmış point olmalıdır."
        )
    if worker_config is not None:
        worker_config = build_historical_worker_config(
            worker_config.ticker_workers,
            worker_config.funding_workers,
            worker_config.analysis_workers,
        )
        if quota_mode == QUOTA_ADAPTIVE_PROBE:
            raise ValueError("Adaptive mode legacy worker override ile birlikte kullanılamaz.")

    # A fresh safe run needs proof before expensive scanning or run creation.
    # Resumes restore their persisted mode and embedded proof below instead.
    initial_cache_attestation = initial_cache_attestation_hash = None
    if (
        not resume_directory
        and enable_post_entry_collection
        and POST_ENTRY_CONFIG.enabled
        and benchmark_scope != BENCHMARK_SCAN_ONLY
        and post_entry_cache_mode == "safe"
    ):
        initial_cache_attestation, initial_cache_attestation_hash = (
            _load_attestation(post_entry_cache_attestation)
        )

    run_started = datetime.now(timezone.utc)
    run_started_monotonic = time.monotonic()
    requested_run_id = (
        Path(resume_directory).name if resume_directory
        else batch_run_base_name(batch_context)
    )
    runs_root_existed = BACKTEST_RUNS_PATH.exists()
    lock_path = acquire_batch_lock(requested_run_id)
    request_metrics = RequestMetrics()
    ACTIVE_REQUEST_METRICS = request_metrics
    DISCOVERED_FUTURES_WEIGHT_LIMIT_1M = None
    run_dir = None
    telemetry = None
    limiter_registry = None
    previous_metadata = {}
    previous_progress = {}
    timeline = []
    payload_store = None
    timeline_journal = None
    must_resume_post_entry_stage4 = False
    try:
        if resume_directory:
            run_dir = Path(resume_directory).resolve()
            previous_metadata = load_json_file(run_dir / "run_metadata.json", {})
            if previous_metadata.get("status") == RUN_STATUS_COMPLETED:
                recover_incomplete_artifact_seals(run_dir)
            else:
                rollback_artifact_seals_for_resume(run_dir)
                recover_incomplete_artifact_seals(run_dir)
            assert_no_artifact_conflicts(run_dir)
            if (
                previous_metadata.get("runStorage", {}).get("schemaVersion")
                != RUN_STORAGE_SCHEMA_VERSION
            ):
                raise ValueError(
                    "Bu run storage schema 2.0 append-only journal taşımıyor; "
                    "Faz 1 run in-place resume edilemez. Yeni bir backtest başlatın."
                )
            previous_research_hash = previous_metadata.get(
                "modelMetadata", {}
            ).get("marketStructureResearchConfigHash")
            previous_research_version = previous_metadata.get(
                "modelMetadata", {}
            ).get("marketStructureResearchVersion")
            previous_research_flags = previous_metadata.get(
                "modelMetadata", {}
            ).get("marketStructureResearchFeatureFlags")
            previous_research_enabled = (
                any(bool(value) for value in previous_research_flags.values())
                if isinstance(previous_research_flags, dict)
                else previous_research_hash is not None
            )
            research_resume_contract_active = bool(
                MARKET_STRUCTURE_RESEARCH_CONFIG.any_enabled
                or previous_research_enabled
            )
            current_research_hash = MARKET_STRUCTURE_RESEARCH_CONFIG.config_hash()
            if (
                previous_research_hash is None
                and MARKET_STRUCTURE_RESEARCH_CONFIG.any_enabled
            ):
                raise ValueError(
                    "Research metadata/hash içermeyen legacy run, "
                    "MarketStructure research açıkken resume edilemez. "
                    "Karışık telemetry cohort'u üretilemez."
                )
            if (
                research_resume_contract_active
                and previous_research_hash is not None
                and previous_research_version != MARKET_STRUCTURE_RESEARCH_VERSION
            ):
                raise ValueError(
                    "Resume MarketStructure research sürümü mevcut run ile "
                    "uyuşmuyor. Farklı semantic version cohort'ları "
                    "birleştirilemez."
                )
            if (
                research_resume_contract_active
                and previous_research_hash is not None
                and previous_research_hash != current_research_hash
            ):
                raise ValueError(
                    "Resume MarketStructure research config mevcut run ile "
                    "uyuşmuyor. Karışık ON/OFF veya policy run üretilemez."
                )
            # Preserve the frozen Release-A diagnostic boundary: legacy
            # research metadata/config/version incompatibilities must remain
            # observable before Release-B additive identity validation.  Once
            # the Release-A contract passes, every Release-B identity is still
            # required exactly and missing/mixed cohorts fail closed.
            validate_additive_resume_identities(
                previous_metadata.get("modelMetadata", {})
            )
            validate_artifact_storage_contract(
                previous_metadata.get("artifactStorage")
            )
            payload_store = ResearchPayloadStore(
                run_dir, create=False, defer_manifest_materialization=True
            )
            timeline_journal = TimelineJournal(run_dir, create=False)
            if (
                dataset_id is not None
                and previous_metadata.get("datasetId") not in {None, dataset_id}
            ):
                raise ValueError("Resume datasetId mevcut run metadata ile uyuşmuyor.")
            if (
                dataset_role is not None
                and previous_metadata.get("datasetRole") not in {None, "UNSPECIFIED", dataset_role}
            ):
                raise ValueError("Resume datasetRole mevcut run metadata ile uyuşmuyor.")
            previous_progress = load_json_file(run_dir / "progress.json", {})
            timeline_replay = timeline_journal.replay(
                recover_tail=True, payload_store=payload_store
            )
            timeline = timeline_journal.materialize_timeline(
                timeline_replay, payload_store=payload_store
            )
            validate_run_artifact_references(
                run_dir, payload_store=payload_store
            )
            must_resume_post_entry_stage4 = post_entry_stage4_resume_required(
                previous_metadata
            )
            temporal_manifest_path = (
                run_dir / POST_ENTRY_TEMPORAL_CACHE_MANIFEST_FILENAME
            )
            if temporal_manifest_path.exists():
                temporal_manifest = load_json_file(temporal_manifest_path, {})
                resumed_cache_mode = normalize_post_entry_cache_mode(
                    temporal_manifest.get("mode")
                )
                embedded_attestation = temporal_manifest.get("attestation")
                if (
                    resumed_cache_mode == "safe"
                    and isinstance(embedded_attestation, dict)
                    and embedded_attestation.get("schemaVersion")
                    != ATTESTATION_SCHEMA_VERSION
                ):
                    raise ValueError(
                        "Legacy safe cache attestation in-place resume edilemez. "
                        "Stage-4'ü yeni bir run klasöründe shadow modda yeniden "
                        "üretip schema 1.1 attestation oluşturun."
                    )
                if (
                    post_entry_cache_mode_explicit
                    and resumed_cache_mode != post_entry_cache_mode
                ):
                    raise ValueError(
                        "Başlamış Stage-4 temporal cache modu resume sırasında değiştirilemez."
                    )
                post_entry_cache_mode = resumed_cache_mode
            elif must_resume_post_entry_stage4:
                # Runs created before temporal prefetch remain byte-compatible.
                if post_entry_cache_mode_explicit and post_entry_cache_mode != "off":
                    raise ValueError(
                        "Temporal cache manifestsiz başlamış Stage-4 yalnız off modda resume edilebilir."
                    )
                post_entry_cache_mode = "off"
            elif not post_entry_cache_mode_explicit:
                # Before this default change, pre-Stage-4 runs without a
                # manifest implicitly used shadow. Keep that legacy choice.
                post_entry_cache_mode = "shadow"
            if post_entry_cache_attestation is not None and post_entry_cache_mode != "safe":
                raise ValueError(
                    "post-entry cache attestation yalnız safe modda kullanılabilir."
                )
            if must_resume_post_entry_stage4 and not enable_post_entry_collection:
                raise ValueError(
                    "POST_ENTRY_STAGE_4 başlamış bir run resume sırasında "
                    "post-entry collection kapatılamaz."
                )
            if must_resume_post_entry_stage4 and not POST_ENTRY_CONFIG.enabled:
                raise RuntimeError(
                    "POST_ENTRY_STAGE_4 başlamış run aktif post-entry config "
                    "olmadan devam ettirilemez."
                )
            previous_metadata["resumeCount"] = previous_metadata.get("resumeCount", 0) + 1
            previous_metadata["lastResumedAtUtc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            quota_mode = normalize_quota_mode(
                quota_mode if quota_mode_explicit
                else previous_metadata.get("quotaMode", quota_mode)
            )
            telemetry_mode = normalize_telemetry_mode(
                telemetry_mode if telemetry_mode_explicit
                else previous_metadata.get("telemetryMode", telemetry_mode)
            )
            benchmark_scope = normalize_scope(
                benchmark_scope if benchmark_scope_explicit
                else previous_metadata.get("benchmarkScope", benchmark_scope)
            )
            if (
                must_resume_post_entry_stage4
                and benchmark_scope == BENCHMARK_SCAN_ONLY
            ):
                raise ValueError(
                    "POST_ENTRY_STAGE_4 başlamış bir run resume sırasında "
                    "SCAN_ONLY benchmark kapsamına geçirilemez."
                )
            post_entry_workers, post_entry_workers_source = (
                resolve_resumed_post_entry_workers(
                    previous_metadata,
                    post_entry_workers if post_entry_workers_explicit else None,
                )
            )

        # Stage 21 is opt-in by run creation time.  Pre-Stage-21 runs remain
        # byte-compatible on resume and are never silently backfilled.
        pareto_selection_enabled = (
            validate_pareto_metadata(previous_metadata)
            if resume_directory else True
        )

        saved_first_touch_1m = previous_metadata.get("firstTouch1mEnabled", False)
        if type(saved_first_touch_1m) is not bool:
            raise ValueError("Resume firstTouch1mEnabled metadata geçersiz.")
        if resume_directory and enable_first_touch_1m is not None and (
            enable_first_touch_1m != saved_first_touch_1m
        ):
            raise ValueError("Resume 1m First-TP/SL kapsamı değiştirilemez; ayrı çıktı kullanın.")
        if enable_first_touch_1m is None:
            enable_first_touch_1m = saved_first_touch_1m
        if enable_first_touch_1m and (
            not enable_post_entry_collection or not POST_ENTRY_CONFIG.enabled
            or benchmark_scope in {BENCHMARK_SCAN_ONLY, BENCHMARK_EVALUATION_ONLY}
        ):
            raise ValueError("1m First-TP/SL tam post-entry backtest gerektirir.")
        previous_metadata["firstTouch1mEnabled"] = enable_first_touch_1m

        previous_parallel_execution = previous_metadata.get("parallelExecution", {})
        previous_parallel_profile = previous_parallel_execution.get("profileName")
        previous_controller_profile = previous_metadata.get(
            "profileController", {}
        ).get("currentProfile")
        requested_profile = normalize_profile_name(
            parallel_profile
            or previous_controller_profile
            or (
                previous_parallel_profile
                if previous_parallel_profile in PARALLEL_PROFILES else None
            )
            or "P0"
        )
        if not resume_directory and requested_profile == "P3":
            raise ValueError(
                "P3 doğrudan başlatılamaz; P2 üzerinde iki sağlıklı point sonrası denenmelidir."
            )
        profile_controller = AdaptiveProfileController(
            requested_profile, transition_points=profile_transition_points
        )
        profile_controller.restore(previous_metadata.get("profileController"))
        restored_custom_parallel = None
        if (
            resume_directory
            and worker_config is None
            and not parallel_profile_explicit
            and previous_parallel_profile == "CUSTOM"
        ):
            base = profile_config(requested_profile)
            restored_custom_parallel = ParallelExecutionConfig(
                profile_name="CUSTOM",
                ticker_workers=int(previous_parallel_execution.get(
                    "tickerWorkers", previous_metadata.get("tickerWorkers", base.ticker_workers)
                )),
                phase1_workers=int(previous_parallel_execution.get(
                    "phase1Workers", previous_metadata.get("analysisWorkers", base.phase1_workers)
                )),
                funding_workers=int(previous_parallel_execution.get(
                    "fundingWorkers", previous_metadata.get("fundingWorkers", base.funding_workers)
                )),
                phase2_workers=int(previous_parallel_execution.get(
                    "phase2Workers", previous_metadata.get("analysisWorkers", base.phase2_workers)
                )),
                outcome_workers=int(previous_parallel_execution.get(
                    "outcomeWorkers", base.outcome_workers
                )),
                tp_sl_workers=int(previous_parallel_execution.get(
                    "tpSlWorkers", base.tp_sl_workers
                )),
                kline_concurrency=int(previous_parallel_execution.get(
                    "klineConcurrency", base.kline_concurrency
                )),
                funding_concurrency=int(previous_parallel_execution.get(
                    "fundingConcurrency", base.funding_concurrency
                )),
                oi_concurrency=int(previous_parallel_execution.get(
                    "oiConcurrency", base.oi_concurrency
                )),
                spot_concurrency=int(previous_parallel_execution.get(
                    "spotConcurrency", base.spot_concurrency
                )),
                outcome_kline_concurrency=int(previous_parallel_execution.get(
                    "outcomeKlineConcurrency", base.outcome_kline_concurrency
                )),
                post_entry_workers=int(previous_parallel_execution.get(
                    "postEntryWorkers", base.post_entry_workers
                )),
            )
        if worker_config is not None:
            parallel_config = parallel_config_from_worker_config(
                worker_config, requested_profile
            )
        elif restored_custom_parallel is not None:
            parallel_config = restored_custom_parallel
            worker_config = historical_worker_config_from_parallel(parallel_config)
        else:
            parallel_config = profile_controller.config
            worker_config = historical_worker_config_from_parallel(parallel_config)
        parallel_config = parallel_config_with_post_entry_workers(
            parallel_config, post_entry_workers
        )

        limiter_registry = EndpointConcurrencyRegistry(parallel_config)
        ACTIVE_ENDPOINT_LIMITERS = limiter_registry
        ACTIVE_PARALLEL_PROFILE_NAME = parallel_config.profile_name
        if telemetry_mode != TELEMETRY_OFF:
            telemetry = RateLimitTelemetry(
                telemetry_mode=telemetry_mode, quota_mode=quota_mode,
                run_id=requested_run_id,
            )
            if resume_directory:
                telemetry.restore_summary(
                    load_json_file(run_dir / "api_quota_summary.json", {})
                )
                telemetry.attach_run_directory(run_dir, resume=True)
            telemetry.set_runtime_context(
                profile_name=ACTIVE_PARALLEL_PROFILE_NAME, point_index=None,
                stage="CATALOG_INITIALIZATION",
            )
            ACTIVE_RATE_LIMIT_TELEMETRY = telemetry

        # Catalog initialization intentionally precedes a new run directory.
        with request_stage_scope("CATALOG_INITIALIZATION"):
            futures_catalog = get_exchange_symbols()
            try:
                spot_catalog = get_spot_symbols(); spot_catalog_available = True
            except RuntimeError:
                spot_catalog = set(); spot_catalog_available = False
        ACTIVE_HISTORICAL_CANDLE_CACHE = DailyHistoricalCandleCache(
            int(batch_context.effective_times_utc[-1].timestamp() * 1000),
            _load_historical_base_candles,
            passthrough_exceptions=(QuotaEmergencyError,),
        )
        market_structure_history_cache = {}
        historical_ticker_cache = {}
        (
            market_structure_history_start_ms,
            market_structure_history_end_ms,
        ) = market_structure_batch_history_bounds(batch_context)

        if quota_mode == QUOTA_ADAPTIVE_PROBE and telemetry is not None:
            catalog_quota = telemetry.stage_summary("CATALOG_INITIALIZATION")
            catalog_metrics = {
                **catalog_quota,
                "status": None,
                "pointDurationSeconds": 0.0,
                "demandPresent": True,
                "quotaTelemetryAvailable": bool(
                    telemetry.general_weight_limit_1m is not None
                    and isinstance(catalog_quota.get("peakUtilizationPct"), (int, float))
                ),
            }
            if profile_controller.issue_reasons(catalog_metrics):
                catalog_decision = profile_controller.record_point(catalog_metrics)
                parallel_config = parallel_config_with_post_entry_workers(
                    profile_controller.config, post_entry_workers
                )
                worker_config = historical_worker_config_from_parallel(parallel_config)
                limiter_registry.apply_config(parallel_config)
                ACTIVE_PARALLEL_PROFILE_NAME = parallel_config.profile_name
                telemetry.set_runtime_context(
                    profile_name=ACTIVE_PARALLEL_PROFILE_NAME,
                    point_index=None,
                    stage="CATALOG_INITIALIZATION",
                )
                print(
                    "[catalog] Profil: "
                    f"{catalog_decision.previous_profile} → {catalog_decision.next_profile} "
                    f"({catalog_decision.action}; {', '.join(catalog_decision.reasons)})",
                    flush=True,
                )

        if not resume_directory:
            run_dir = create_batch_run_directory(batch_context)
            if (
                enable_post_entry_collection and POST_ENTRY_CONFIG.enabled
                and benchmark_scope != BENCHMARK_SCAN_ONLY
            ):
                _initialize_cache_manifest(
                    run_dir, post_entry_cache_mode,
                    initial_cache_attestation, initial_cache_attestation_hash,
                )
                # The validated proof is frozen in the run. An external proof
                # file need not remain available throughout a long scan.
                post_entry_cache_attestation = None
            timeline = []
            payload_store = ResearchPayloadStore(
                run_dir, create=True, defer_manifest_materialization=True
            )
            payload_store.checkpoint_manifest(materialize=False)
            timeline_journal = TimelineJournal(run_dir, create=True)
            if telemetry is not None:
                telemetry.attach_run_directory(run_dir, resume=False)

        run_snapshot_outcome_version = resolve_run_snapshot_outcome_version(
            previous_metadata, resume=bool(resume_directory)
        )

        if resume_directory:
            for field, count in previous_progress.get("requestCounts", {}).items():
                if field in REQUEST_COUNT_FIELDS and count:
                    request_metrics.increment(field, int(count))

        worker_config = worker_config or build_historical_worker_config(
            metadata=previous_metadata
        )

        previous_elapsed = float(previous_progress.get("elapsedSeconds") or 0)
        previous_successful_point_count = int(
            previous_progress.get("successfulPointDurationCount")
            if previous_progress.get("successfulPointDurationCount") is not None
            else previous_progress.get("processedPointCount") or 0
        )
        previous_successful_duration_total = float(
            previous_progress.get("successfulPointDurationTotalSeconds")
            if previous_progress.get("successfulPointDurationTotalSeconds") is not None
            else (previous_progress.get("averagePointDurationSeconds") or 0)
                 * previous_successful_point_count
        )

        metadata = batch_metadata(
            batch_context, run_dir, run_started, "RUNNING", timeline,
            worker_config, previous_metadata, request_metrics.snapshot(),
            parallel_config=parallel_config, quota_mode=quota_mode,
            telemetry_mode=telemetry_mode, benchmark_scope=benchmark_scope,
            profile_controller=profile_controller.to_dict(),
            quota_summary=telemetry.summary() if telemetry is not None else None,
            pareto_selection_enabled=pareto_selection_enabled,
            post_entry_workers_source=post_entry_workers_source,
            dataset_id=dataset_id, dataset_role=dataset_role,
        )
        metadata["profileTransitionPoints"] = PROFILE_TRANSITION_POINTS
        metadata["configuredProfiles"] = {
            name: profile_config(name).to_dict() for name in PROFILE_ORDER
        }
        role_policy_prereg_locked = role_policy_untouched_validation_locked(
            metadata.get("datasetRole")
        )
        metadata["rolePolicyUntouchedValidationGate"] = {
            "locked": role_policy_prereg_locked,
            "status": (
                "BLOCKED_PREREG_NOT_READY"
                if role_policy_prereg_locked else "NOT_APPLICABLE"
            ),
            "episodeInspectionAllowed": not role_policy_prereg_locked,
            "counterfactualOutcomeEvaluationAllowed": (
                not role_policy_prereg_locked
            ),
        }
        metadata_snapshot_version = metadata.get("modelMetadata", {}).get(
            "snapshotOutcomeVersion"
        )
        if str(metadata_snapshot_version) != run_snapshot_outcome_version:
            raise RuntimeError(
                "Run metadata snapshot contract sürümü çözümlenen run sürümüyle uyuşmuyor."
            )
        if enable_tp_sl:
            metadata_tp_sl_version = metadata.get("modelMetadata", {}).get(
                "tpSlSimulationVersion"
            )
            if metadata_tp_sl_version is None and resume_directory:
                # Pre-Stage-16 runs retain their original measurement contract.
                # They can still be resumed, but TP/SL artifacts are not silently
                # backfilled into the historical run.
                enable_tp_sl = False
            elif str(metadata_tp_sl_version) != TP_SL_SIMULATION_VERSION:
                raise RuntimeError(
                    "Run metadata TP/SL simulation sürümü desteklenmiyor."
                )
        write_json_file(run_dir / "run_metadata.json", metadata)
        successful_durations = []
        initial_elapsed = previous_elapsed + time.monotonic() - run_started_monotonic
        progress = build_batch_progress(
            run_dir.name, "RUNNING", batch_context, timeline, 0, None,
            initial_elapsed, successful_durations,
            previous_elapsed, previous_successful_duration_total,
            previous_successful_point_count, bool(resume_directory),
            request_metrics.snapshot(),
        )
        write_json_file(run_dir / "progress.json", progress)
        post_entry_repository = PostEntryTrackerRepository(POST_ENTRY_CONFIG)
        post_entry_store = None
        post_entry_state_path = run_dir / POST_ENTRY_TRACKER_STATE_FILENAME
        if must_resume_post_entry_stage4 and not post_entry_state_path.exists():
            raise RuntimeError(
                "POST_ENTRY_STAGE_4 başlamış run tracker state olmadan "
                "tamamlanamaz."
            )
        must_validate_existing_post_entry_state = bool(
            resume_directory and post_entry_state_path.exists()
        )
        if POST_ENTRY_CONFIG.enabled or must_validate_existing_post_entry_state:
            validation_store = PostEntryTrackerStateStore(
                post_entry_state_path, POST_ENTRY_CONFIG
            )
            post_entry_repository = validation_store.load()
            if POST_ENTRY_CONFIG.enabled:
                post_entry_store = validation_store
        if must_resume_post_entry_stage4 and not post_entry_repository.all():
            raise RuntimeError(
                "POST_ENTRY_STAGE_4 başlamış run tracker olmadan tamamlanamaz."
            )
        state, history = rebuild_batch_lifecycle(timeline)
        long_state, long_history = rebuild_long_lifecycles(
            timeline, continuity_grace_steps=BATCH_CONTINUITY_GRACE_STEPS
        )
        policy_episodes = (
            [] if role_policy_prereg_locked else rebuild_policy_episodes(
                timeline, canonical_history=history
            )
        )
        initial_post_entry_registrations = register_main_lifecycles_from_timeline(
            timeline, post_entry_repository, POST_ENTRY_CONFIG
        )
        if post_entry_store is not None and any(
            item.status == REGISTRATION_REGISTERED
            for item in initial_post_entry_registrations
        ):
            post_entry_store.save(post_entry_repository)
        candidate_variant_result = rebuild_candidate_variant_lifecycles(
            timeline, apply_lifecycle_step,
            continuity_grace_steps=BATCH_CONTINUITY_GRACE_STEPS,
        )
        pareto_result = None
        pareto_first_touch_results = []
        if pareto_selection_enabled:
            if resume_directory and (run_dir / "pareto_selection").exists():
                # Validate all durable Stage 21 inputs before deterministic replay.
                load_pareto_artifacts(run_dir)
            pareto_result = rebuild_pareto_lifecycles(
                timeline, apply_lifecycle_step,
                continuity_grace_steps=BATCH_CONTINUITY_GRACE_STEPS,
            )
            pareto_first_touch_results = build_pending_first_touch_results(
                pareto_result
            )
        # The lifecycle history is still empty/incomplete on a fresh batch at
        # this point.  Build Stage-36 first-touch rows only after the scan has
        # finished so newly discovered shadow lifecycles are included.
        market_structure_first_touch_results = []
        market_structure_first_touch_error = None
        existing_snapshot_records = read_snapshot_outcomes(
            run_dir / "snapshot_outcomes.jsonl",
            payload_store=payload_store,
            hydrate=False,
        ) if resume_directory else []
        metadata_ref = build_model_metadata_ref(
            metadata["modelMetadata"],
            snapshot_outcome_version=run_snapshot_outcome_version,
        )
        snapshot_records = rebuild_snapshot_outcomes(
            timeline, existing_snapshot_records,
            snapshot_outcome_version=run_snapshot_outcome_version,
            model_metadata_ref=metadata_ref,
        )
        existing_lifecycle_tp_sl = (
            read_tp_sl_simulations(
                run_dir / TP_SL_LIFECYCLE_ARTIFACT,
                payload_store=payload_store,
                hydrate=False,
            )
            if enable_tp_sl and resume_directory else []
        )
        existing_snapshot_tp_sl = (
            read_tp_sl_simulations(
                run_dir / TP_SL_SNAPSHOT_ARTIFACT,
                payload_store=payload_store,
                hydrate=False,
            )
            if enable_tp_sl and resume_directory else []
        )
        lifecycle_tp_sl_records = (
            rebuild_tp_sl_simulations(
                history["signals"], TP_SL_UNIVERSE_LIFECYCLE,
                existing_lifecycle_tp_sl, metadata_ref,
            ) if enable_tp_sl else []
        )
        snapshot_tp_sl_records = (
            rebuild_tp_sl_simulations(
                snapshot_records, TP_SL_UNIVERSE_SNAPSHOT,
                existing_snapshot_tp_sl, metadata_ref,
            ) if enable_tp_sl else []
        )
        # Schema 2.0 keeps lifecycle/candidate/Pareto/timeline artifacts as
        # derived views.  They are materialized only at controlled stop or
        # finalization boundaries, never at normal point startup/checkpoint.

        interrupted = False
        quota_emergency_stop = False
        outcome_evaluation_duration = None
        tp_sl_evaluation_duration = None
        mfe_path_analysis = None
        try:
            completed_times = {
                row["effectiveTimeUtc"] for row in timeline if row.get("status") == "COMPLETED"
            }
            for index, point in enumerate(batch_context.effective_times_utc, 1):
                point_iso = point.isoformat(timespec="seconds")
                if point_iso in completed_times:
                    continue
                previous_point_row = next(
                    (
                        existing_row for existing_row in timeline
                        if existing_row.get("effectiveTimeUtc") == point_iso
                    ),
                    None,
                )
                if quota_mode == QUOTA_ADAPTIVE_PROBE:
                    parallel_config = parallel_config_with_post_entry_workers(
                        profile_controller.config, post_entry_workers
                    )
                    worker_config = historical_worker_config_from_parallel(parallel_config)
                limiter_registry.apply_config(parallel_config)
                ACTIVE_PARALLEL_PROFILE_NAME = parallel_config.profile_name
                if telemetry is not None:
                    telemetry.set_runtime_context(
                        profile_name=ACTIVE_PARALLEL_PROFILE_NAME,
                        point_index=index, stage="POINT_START",
                    )
                print(
                    f"[{index}/{len(batch_context.effective_times_utc)}] {point_iso} başladı "
                    f"[{ACTIVE_PARALLEL_PROFILE_NAME}]",
                    flush=True,
                )
                point_started_monotonic = time.monotonic()
                progress = build_batch_progress(
                    run_dir.name, "RUNNING", batch_context, timeline, index, point_iso,
                    previous_elapsed + point_started_monotonic - run_started_monotonic,
                    successful_durations, previous_elapsed,
                    previous_successful_duration_total, previous_successful_point_count,
                    bool(resume_directory), request_metrics.snapshot(),
                )
                context = AnalysisContext(
                    HISTORICAL_MODE, batch_context.timezone_name, point, point,
                    int(point.timestamp() * 1000), int(point.timestamp() * 1000),
                    batch_context.server_time_ms,
                )
                scan_started_perf_counter = time.perf_counter()
                try:
                    point_request_counts_before = request_metrics.snapshot()
                    snapshot = run_historical_snapshot(
                        context, lifecycle_mode=True, futures_catalog=futures_catalog,
                        spot_symbols_cache=spot_catalog,
                        spot_catalog_available=spot_catalog_available,
                        progress_callback=lambda message: print(f"  {message}", flush=True),
                        worker_config=worker_config, parallel_config=parallel_config,
                        historical_ticker_cache=historical_ticker_cache,
                        market_structure_history_cache=market_structure_history_cache,
                        market_structure_history_start_ms=market_structure_history_start_ms,
                        market_structure_history_end_ms=market_structure_history_end_ms,
                    )
                    history_by_id = {
                        record.get("signalId"): record
                        for record in history.get("signals", [])
                        if isinstance(record, dict)
                    }
                    active_entry_prices = {
                        symbol: history_by_id.get(active.get("signalId"), {}).get(
                            "signalPrice"
                        )
                        for symbol, active in state.items()
                        if isinstance(active, dict)
                    }
                    row = {
                        "effectiveTimeUtc": point_iso, "status": "COMPLETED",
                        "modelMetadataRef": build_model_metadata_ref(
                            metadata["modelMetadata"],
                            snapshot_outcome_version=run_snapshot_outcome_version,
                        ),
                        "summary": snapshot["summary"],
                        "rejectionSummary": snapshot["rejectionSummary"],
                        "matchedResults": [
                            build_persistent_historical_result(
                                item,
                                entry_price=active_entry_prices.get(
                                    item.get("symbol")
                                ),
                            )
                            for item in snapshot["results"]
                        ],
                        "uncertainSymbols": sorted(snapshot["uncertainSymbols"]),
                        "parallelProfile": ACTIVE_PARALLEL_PROFILE_NAME,
                        "parallelExecution": parallel_config.to_dict(),
                    }
                except KeyboardInterrupt:
                    raise
                except Exception as error:
                    row = {
                        "effectiveTimeUtc": point_iso, "status": "FAILED",
                        "modelMetadataRef": build_model_metadata_ref(
                            metadata["modelMetadata"],
                            snapshot_outcome_version=run_snapshot_outcome_version,
                        ),
                        "error": str(error), "matchedResults": [],
                        "parallelProfile": ACTIVE_PARALLEL_PROFILE_NAME,
                        "parallelExecution": parallel_config.to_dict(),
                    }
                    print(f"  Point failed: {error}", file=sys.stderr)
                point_request_counts = RequestMetrics.difference(
                    request_metrics.snapshot(), point_request_counts_before
                )
                row.setdefault("summary", {})["requestCounts"] = point_request_counts
                scan_duration = time.perf_counter() - scan_started_perf_counter
                # Backward-compatible pre-postprocessing duration.  This keeps the
                # original Stage 20 timing call position while scanDurationSeconds
                # measures run_historical_snapshot itself.
                point_duration = time.monotonic() - point_started_monotonic
                row["pointDurationSeconds"] = round(point_duration, 6)
                row["scanDurationSeconds"] = round(scan_duration, 6)
                point_quota_summary = (
                    telemetry.point_summary(index) if telemetry is not None else {}
                )
                row["apiQuota"] = point_quota_summary
                point_quota_request_count = int(
                    point_quota_summary.get("requestCount") or 0
                )
                point_quota_peak = point_quota_summary.get("peakUtilizationPct")
                if (
                    point_quota_request_count == 0
                    and not isinstance(point_quota_peak, (int, float))
                ):
                    # No request means no quota was consumed by this point. This is
                    # safe to treat as zero usage; missing headers are only unsafe
                    # when the point actually sent requests.
                    point_quota_peak = 0.0
                decision_metrics = {
                    **point_quota_summary,
                    "peakUtilizationPct": point_quota_peak,
                    "status": row.get("status"),
                    "pointDurationSeconds": point_duration,
                    "demandPresent": bool(
                        row.get("summary", {}).get("volumeCandidateSymbols", 0)
                        or row.get("summary", {}).get("matchedSymbols", 0)
                    ),
                    "quotaTelemetryAvailable": bool(
                        point_quota_request_count == 0
                        or (
                            telemetry is not None
                            and telemetry.general_weight_limit_1m is not None
                            and isinstance(point_quota_peak, (int, float))
                        )
                    ),
                }
                if quota_mode == QUOTA_ADAPTIVE_PROBE:
                    profile_decision = profile_controller.record_point(decision_metrics)
                else:
                    profile_decision = {
                        "previousProfile": ACTIVE_PARALLEL_PROFILE_NAME,
                        "nextProfile": ACTIVE_PARALLEL_PROFILE_NAME,
                        "action": "FIXED" if quota_mode == QUOTA_FIXED_PROFILE else "OBSERVE_ONLY",
                        "reasons": [],
                        "completedPointsSinceTransition": 0,
                        "emergencyStop": False,
                    }
                if hasattr(profile_decision, "to_dict"):
                    profile_decision = profile_decision.to_dict()
                row["profileDecision"] = profile_decision
                if profile_decision.get("action") in {"PROMOTE", "FALLBACK", "HOLD_AT_MINIMUM"}:
                    print(
                        f"  Profil: {profile_decision['previousProfile']} → "
                        f"{profile_decision['nextProfile']} "
                        f"({profile_decision['action']}; "
                        f"{', '.join(profile_decision.get('reasons', []))})",
                        flush=True,
                    )
                quota_emergency_stop = bool(profile_decision.get("emergencyStop"))
                # The scanner used the full payload above.  From this durable
                # boundary onward the long-lived timeline/RAM state carries
                # content-addressed references only.
                row = payload_store.compact_copy(row)
                journal_source = copy.deepcopy(row)
                journal_source.pop("pointDurationSeconds", None)
                journal_source.pop("scanDurationSeconds", None)
                timeline = [item for item in timeline if item.get("effectiveTimeUtc") != point_iso]
                timeline.append(row)
                lifecycle_rebuild_started = time.perf_counter()
                state, history = rebuild_batch_lifecycle(timeline)
                long_state, long_history = rebuild_long_lifecycles(
                    timeline, continuity_grace_steps=BATCH_CONTINUITY_GRACE_STEPS
                )
                policy_episodes = (
                    [] if role_policy_prereg_locked else rebuild_policy_episodes(
                        timeline, canonical_history=history
                    )
                )
                post_entry_registration_results = register_main_lifecycle_results(
                    row.get("lifecycleResults", []),
                    post_entry_repository, POST_ENTRY_CONFIG,
                )
                post_entry_state_changed = any(
                    item.status == REGISTRATION_REGISTERED
                    for item in post_entry_registration_results
                )
                lifecycle_rebuild_duration = (
                    time.perf_counter() - lifecycle_rebuild_started
                )
                candidate_variant_rebuild_started = time.perf_counter()
                candidate_variant_result = rebuild_candidate_variant_lifecycles(
                    timeline, apply_lifecycle_step,
                    continuity_grace_steps=BATCH_CONTINUITY_GRACE_STEPS,
                )
                candidate_variant_rebuild_duration = (
                    time.perf_counter() - candidate_variant_rebuild_started
                )
                pareto_selection_rebuild_duration = 0.0
                if pareto_selection_enabled:
                    pareto_selection_rebuild_started = time.perf_counter()
                    pareto_result = rebuild_pareto_lifecycles(
                        timeline, apply_lifecycle_step,
                        continuity_grace_steps=BATCH_CONTINUITY_GRACE_STEPS,
                    )
                    pareto_first_touch_results = build_pending_first_touch_results(
                        pareto_result
                    )
                    pareto_selection_rebuild_duration = (
                        time.perf_counter() - pareto_selection_rebuild_started
                    )
                previous_snapshot_records = copy.deepcopy(snapshot_records)
                snapshot_rebuild_started = time.perf_counter()
                rebuilt_snapshot_records = rebuild_snapshot_outcomes(
                    timeline, snapshot_records,
                    snapshot_outcome_version=run_snapshot_outcome_version,
                    model_metadata_ref=build_model_metadata_ref(
                        metadata["modelMetadata"],
                        snapshot_outcome_version=run_snapshot_outcome_version,
                    ),
                )
                snapshot_state_changed = snapshot_outcome_records_changed(
                    previous_snapshot_records, rebuilt_snapshot_records,
                    run_snapshot_outcome_version,
                )
                snapshot_records = rebuilt_snapshot_records
                snapshot_rebuild_duration = (
                    time.perf_counter() - snapshot_rebuild_started
                )
                previous_lifecycle_tp_sl = copy.deepcopy(lifecycle_tp_sl_records)
                previous_snapshot_tp_sl = copy.deepcopy(snapshot_tp_sl_records)
                tp_sl_rebuild_started = time.perf_counter()
                if enable_tp_sl:
                    lifecycle_tp_sl_records = rebuild_tp_sl_simulations(
                        history["signals"], TP_SL_UNIVERSE_LIFECYCLE,
                        lifecycle_tp_sl_records, metadata_ref,
                    )
                    snapshot_tp_sl_records = rebuild_tp_sl_simulations(
                        snapshot_records, TP_SL_UNIVERSE_SNAPSHOT,
                        snapshot_tp_sl_records, metadata_ref,
                    )
                tp_sl_state_changed = enable_tp_sl and (
                    previous_lifecycle_tp_sl != lifecycle_tp_sl_records
                    or previous_snapshot_tp_sl != snapshot_tp_sl_records
                )
                tp_sl_rebuild_duration = (
                    time.perf_counter() - tp_sl_rebuild_started
                )
                elapsed = (
                    previous_elapsed
                    + point_started_monotonic
                    - run_started_monotonic
                    + point_duration
                )
                progress = build_batch_progress(
                    run_dir.name, "RUNNING", batch_context, timeline, index, point_iso,
                    elapsed, successful_durations, previous_elapsed,
                    previous_successful_duration_total, previous_successful_point_count,
                    bool(resume_directory), request_metrics.snapshot(),
                )
                checkpoint_started_perf_counter = time.perf_counter()
                journal_entry = timeline_journal.append(
                    journal_source, payload_store=payload_store
                )
                if snapshot_state_changed:
                    write_snapshot_outcome_checkpoint(
                        run_dir, snapshot_records, run_metadata=metadata,
                        snapshot_outcome_version=run_snapshot_outcome_version,
                        payload_store=payload_store,
                        checkpoint_payload_manifest=False,
                    )
                if tp_sl_state_changed:
                    write_tp_sl_simulation_artifacts(
                        run_dir, lifecycle_tp_sl_records, snapshot_tp_sl_records,
                        run_metadata=metadata,
                        payload_store=payload_store,
                        checkpoint_payload_manifest=False,
                    )
                if post_entry_store is not None and post_entry_state_changed:
                    post_entry_store.save(post_entry_repository)
                payload_store.checkpoint_manifest(
                    materialize=False,
                    timeline_entry_sha256=journal_entry["entrySha256"],
                )
                temporary_candidate_variant_summary = candidate_variant_summary(
                    candidate_variant_result
                )
                temporary_snapshot_summary = snapshot_outcome_summary(snapshot_records, run_snapshot_outcome_version)
                temporary_tp_sl_summary = (
                    tp_sl_simulation_summary(
                        lifecycle_tp_sl_records, snapshot_tp_sl_records
                    ) if enable_tp_sl else None
                )
                temporary_quota_summary = (
                    telemetry.checkpoint() if telemetry is not None else None
                )
                next_parallel_config = parallel_config_with_post_entry_workers(
                    (
                        profile_controller.config
                        if quota_mode == QUOTA_ADAPTIVE_PROBE else parallel_config
                    ),
                    post_entry_workers,
                )
                progress.update({
                    "quotaMode": quota_mode,
                    "telemetryMode": telemetry_mode,
                    "parallelProfile": ACTIVE_PARALLEL_PROFILE_NAME,
                    "nextParallelProfile": next_parallel_config.profile_name,
                    "profileTransitionPoints": PROFILE_TRANSITION_POINTS,
                    "profileController": profile_controller.to_dict(),
                    "apiQuotaSummary": copy.deepcopy(temporary_quota_summary),
                })
                temporary_summary = build_backtest_summary(
                    batch_context, history, timeline, progress["failedPointCount"],
                    empty_historical_outcome_summary(history), request_metrics.snapshot(),
                    metadata["modelMetadata"], temporary_snapshot_summary,
                    temporary_tp_sl_summary, temporary_quota_summary,
                    {
                        **next_parallel_config.to_dict(),
                        "profileController": profile_controller.to_dict(),
                    },
                    benchmark_scope, temporary_candidate_variant_summary,
                )
                metadata = batch_metadata(
                    batch_context, run_dir, run_started, "RUNNING", timeline,
                    historical_worker_config_from_parallel(next_parallel_config),
                    metadata, request_metrics.snapshot(),
                    parallel_config=next_parallel_config, quota_mode=quota_mode,
                    telemetry_mode=telemetry_mode, benchmark_scope=benchmark_scope,
                    profile_controller=profile_controller.to_dict(),
                    quota_summary=temporary_quota_summary,
                    pareto_selection_enabled=pareto_selection_enabled,
                    post_entry_workers_source=post_entry_workers_source,
                    dataset_id=dataset_id, dataset_role=dataset_role,
                )
                metadata["profileTransitionPoints"] = PROFILE_TRANSITION_POINTS
                metadata["configuredProfiles"] = {
                    name: profile_config(name).to_dict() for name in PROFILE_ORDER
                }
                checkpoint_duration = (
                    time.perf_counter() - checkpoint_started_perf_counter
                )
                point_wall_duration = (
                    time.monotonic() - point_started_monotonic
                )
                post_point_duration = max(
                    0.0, point_wall_duration - scan_duration
                )
                row.update({
                    "lifecycleRebuildDurationSeconds": round(
                        lifecycle_rebuild_duration, 6
                    ),
                    "candidateVariantRebuildDurationSeconds": round(
                        candidate_variant_rebuild_duration, 6
                    ),
                    **({
                        "paretoSelectionRebuildDurationSeconds": round(
                            pareto_selection_rebuild_duration, 6
                        ),
                    } if pareto_selection_enabled else {}),
                    "snapshotRebuildDurationSeconds": round(
                        snapshot_rebuild_duration, 6
                    ),
                    "tpSlRebuildDurationSeconds": round(
                        tp_sl_rebuild_duration, 6
                    ),
                    "checkpointDurationSeconds": round(
                        checkpoint_duration, 6
                    ),
                    "postPointProcessingDurationSeconds": round(
                        post_point_duration, 6
                    ),
                    "pointWallDurationSeconds": round(
                        point_wall_duration, 6
                    ),
                })
                row.setdefault("summary", {}).update({
                    "scanDurationSeconds": round(scan_duration, 6),
                    "lifecycleRebuildDurationSeconds": round(
                        lifecycle_rebuild_duration, 6
                    ),
                    "candidateVariantRebuildDurationSeconds": round(
                        candidate_variant_rebuild_duration, 6
                    ),
                    **({
                        "paretoSelectionRebuildDurationSeconds": round(
                            pareto_selection_rebuild_duration, 6
                        ),
                    } if pareto_selection_enabled else {}),
                    "snapshotRebuildDurationSeconds": round(
                        snapshot_rebuild_duration, 6
                    ),
                    "tpSlRebuildDurationSeconds": round(
                        tp_sl_rebuild_duration, 6
                    ),
                    "checkpointDurationSeconds": round(
                        checkpoint_duration, 6
                    ),
                    "postPointProcessingDurationSeconds": round(
                        post_point_duration, 6
                    ),
                    "pointWallDurationSeconds": round(
                        point_wall_duration, 6
                    ),
                })
                timeline_journal.append_metrics({
                    "timelineEntrySha256": journal_entry["entrySha256"],
                    "metricsStatus": "COMPLETE",
                    "pointDurationSeconds": round(point_duration, 6),
                    "scanDurationSeconds": round(scan_duration, 6),
                    "lifecycleRebuildDurationSeconds": round(
                        lifecycle_rebuild_duration, 6
                    ),
                    "candidateVariantRebuildDurationSeconds": round(
                        candidate_variant_rebuild_duration, 6
                    ),
                    **({
                        "paretoSelectionRebuildDurationSeconds": round(
                            pareto_selection_rebuild_duration, 6
                        )
                    } if pareto_selection_enabled else {}),
                    "snapshotRebuildDurationSeconds": round(
                        snapshot_rebuild_duration, 6
                    ),
                    "tpSlRebuildDurationSeconds": round(
                        tp_sl_rebuild_duration, 6
                    ),
                    "checkpointDurationSeconds": round(
                        checkpoint_duration, 6
                    ),
                    "postPointProcessingDurationSeconds": round(
                        post_point_duration, 6
                    ),
                    "pointWallDurationSeconds": round(
                        point_wall_duration, 6
                    ),
                })
                if row["status"] == "COMPLETED":
                    successful_durations.append(point_wall_duration)
                elapsed = (
                    previous_elapsed
                    + time.monotonic()
                    - run_started_monotonic
                )
                progress = build_batch_progress(
                    run_dir.name, "RUNNING", batch_context, timeline,
                    index, point_iso, elapsed, successful_durations,
                    previous_elapsed, previous_successful_duration_total,
                    previous_successful_point_count,
                    bool(resume_directory), request_metrics.snapshot(),
                )
                progress.update({
                    "quotaMode": quota_mode,
                    "telemetryMode": telemetry_mode,
                    "parallelProfile": ACTIVE_PARALLEL_PROFILE_NAME,
                    "nextParallelProfile": next_parallel_config.profile_name,
                    "profileTransitionPoints": PROFILE_TRANSITION_POINTS,
                    "profileController": profile_controller.to_dict(),
                    "apiQuotaSummary": copy.deepcopy(temporary_quota_summary),
                    "pointDurationMetric": "POINT_WALL_DURATION_SECONDS",
                })
                temporary_summary = build_backtest_summary(
                    batch_context, history, timeline,
                    progress["failedPointCount"],
                    empty_historical_outcome_summary(history),
                    request_metrics.snapshot(), metadata["modelMetadata"],
                    temporary_snapshot_summary, temporary_tp_sl_summary,
                    temporary_quota_summary,
                    {
                        **next_parallel_config.to_dict(),
                        "profileController": profile_controller.to_dict(),
                    },
                    benchmark_scope, temporary_candidate_variant_summary,
                )
                metadata = batch_metadata(
                    batch_context, run_dir, run_started, "RUNNING", timeline,
                    historical_worker_config_from_parallel(next_parallel_config),
                    metadata, request_metrics.snapshot(),
                    parallel_config=next_parallel_config,
                    quota_mode=quota_mode,
                    telemetry_mode=telemetry_mode,
                    benchmark_scope=benchmark_scope,
                    profile_controller=profile_controller.to_dict(),
                    quota_summary=temporary_quota_summary,
                    pareto_selection_enabled=pareto_selection_enabled,
                    post_entry_workers_source=post_entry_workers_source,
                    dataset_id=dataset_id, dataset_role=dataset_role,
                )
                metadata["profileTransitionPoints"] = PROFILE_TRANSITION_POINTS
                metadata["configuredProfiles"] = {
                    name: profile_config(name).to_dict()
                    for name in PROFILE_ORDER
                }
                metadata["pointTimingContract"] = {
                    "pointDurationSeconds": "LEGACY_PRE_POSTPROCESSING_DURATION",
                    "etaMetric": "POINT_WALL_DURATION_SECONDS",
                    "pointWallDurationSeconds": (
                        "POINT_START_TO_CORE_PER_POINT_CHECKPOINT_COMPLETE"
                    ),
                    "timingMetadataFlushExcluded": True,
                }
                # Schema 2.0 updates progress once. Timeline, lifecycle,
                # summary and metadata remain derived/boundary artifacts.
                write_json_file(run_dir / "progress.json", progress)
                print(f"  Point duration: {point_duration:.1f}s", flush=True)
                print(f"  Scan duration: {scan_duration:.1f}s", flush=True)
                print(
                    f"  Post-point processing: {post_point_duration:.1f}s",
                    flush=True,
                )
                print(
                    f"  Point wall duration: {point_wall_duration:.1f}s",
                    flush=True,
                )
                print(f"  Elapsed: {elapsed:.1f}s", flush=True)
                print(
                    "  Average point duration: "
                    + (f"{progress['averagePointDurationSeconds']:.1f}s" if progress["averagePointDurationSeconds"] is not None else "n/a"),
                    flush=True,
                )
                print(
                    f"  ETA: {format_duration(progress['estimatedRemainingSeconds'])}",
                    flush=True,
                )
                if quota_emergency_stop:
                    print("  HTTP 418 nedeniyle kota probe durduruldu.", file=sys.stderr)
                    break
        except KeyboardInterrupt:
            interrupted = True

        failed_points = sum(row.get("status") == "FAILED" for row in timeline)
        processed_points = sum(row.get("status") == "COMPLETED" for row in timeline)
        policy_evaluated_episodes = None
        policy_validation_report = (
            role_policy_prereg_locked_report(metadata.get("datasetRole"))
            if role_policy_prereg_locked
            else {
                "validationStatus": "PENDING_COUNTERFACTUAL_OUTCOMES",
                "enforcementAllowed": False,
                "episodeN": len(policy_episodes),
                "hypotheses": {},
            }
        )
        if interrupted or quota_emergency_stop:
            run_status = (
                "INTERRUPTED" if interrupted
                else "FAILED" if processed_points == 0
                else "PARTIAL"
            )
            outcome_summary_data = empty_historical_outcome_summary(history)
            snapshot_outcome_summary_data = snapshot_outcome_summary(
                snapshot_records, run_snapshot_outcome_version
            )
            tp_sl_summary_data = (
                tp_sl_simulation_summary(
                    lifecycle_tp_sl_records, snapshot_tp_sl_records
                ) if enable_tp_sl else None
            )
            snapshot_evaluation_changed = False
        else:
            for record in history["signals"]:
                if record["signalId"] in {entry["signalId"] for entry in state.values()}:
                    record["lifecycleStatus"] = "ACTIVE_AT_RANGE_END"
            policy_episodes = (
                [] if role_policy_prereg_locked else rebuild_policy_episodes(
                    timeline, canonical_history=history
                )
            )
            mark_candidate_variants_active_at_range_end(candidate_variant_result)
            if pareto_selection_enabled:
                mark_pareto_active_at_range_end(pareto_result)
            if benchmark_scope == BENCHMARK_SCAN_ONLY:
                outcome_summary_data = empty_historical_outcome_summary(history)
                snapshot_outcome_summary_data = snapshot_outcome_summary(
                    snapshot_records, run_snapshot_outcome_version
                )
                tp_sl_summary_data = (
                    tp_sl_simulation_summary(
                        lifecycle_tp_sl_records, snapshot_tp_sl_records
                    ) if enable_tp_sl else None
                )
                snapshot_evaluation_changed = False
                run_status = (
                    "FAILED" if processed_points == 0
                    else "PARTIAL" if failed_points else "COMPLETED"
                )
            else:
                try:
                    if quota_mode == QUOTA_ADAPTIVE_PROBE:
                        parallel_config = parallel_config_with_post_entry_workers(
                            profile_controller.config, post_entry_workers
                        )
                    limiter_registry.apply_config(parallel_config)
                    ACTIVE_PARALLEL_PROFILE_NAME = parallel_config.profile_name
                    if telemetry is not None:
                        telemetry.set_runtime_context(
                            profile_name=ACTIVE_PARALLEL_PROFILE_NAME,
                            point_index=None, stage="EVALUATION",
                        )
                    if MARKET_STRUCTURE_RESEARCH_CONFIG.any_enabled:
                        market_structure_first_touch_results = (
                            build_pending_market_structure_first_touch_rows(
                                history
                            )
                        )
                    snapshot_records_before_evaluation = copy.deepcopy(snapshot_records)
                    with evaluation_candle_cache_scope():
                        if enable_tp_sl:
                            tp_started = time.perf_counter()
                            evaluate_tp_sl_with_workers(
                                {
                                    TP_SL_UNIVERSE_LIFECYCLE: lifecycle_tp_sl_records,
                                    TP_SL_UNIVERSE_SNAPSHOT: snapshot_tp_sl_records,
                                },
                                batch_context.server_time_ms,
                                parallel_config.tp_sl_workers,
                            )
                            tp_sl_evaluation_duration = time.perf_counter() - tp_started
                        outcome_started = time.perf_counter()
                        with snapshot_outcome_evaluation_scope(snapshot_records):
                            outcome_summary_data = evaluate_historical_outcomes_with_workers(
                                history["signals"], batch_context.server_time_ms,
                                parallel_config.outcome_workers,
                            )
                        candidate_variant_record_sets = {
                            f"candidate:{variant_id}": candidate_variant_result["histories"][variant_id]["signals"]
                            for variant_id in CANDIDATE_VARIANTS
                        }
                        evaluate_outcome_record_sets(
                            candidate_variant_record_sets,
                            batch_context.server_time_ms,
                            max_workers=parallel_config.outcome_workers,
                        )
                        if pareto_selection_enabled:
                            with request_stage_scope("OUTCOME_EVALUATION"):
                                pareto_first_touch_results = (
                                    evaluate_first_touch_results(
                                        build_pending_first_touch_results(pareto_result),
                                        batch_context.server_time_ms,
                                        get_evaluation_candles,
                                    )
                                )
                        with request_stage_scope("OUTCOME_EVALUATION"):
                            mfe_path_analysis = build_mfe_path_analysis(
                                candidate_variant_result["histories"],
                                batch_context.server_time_ms,
                                get_evaluation_candles,
                            )
                        if market_structure_first_touch_results:
                            try:
                                with request_stage_scope(
                                    "MARKET_STRUCTURE_RESEARCH_VALIDATION"
                                ):
                                    market_structure_first_touch_results = (
                                        evaluate_first_touch_results(
                                            market_structure_first_touch_results,
                                            batch_context.server_time_ms,
                                            get_evaluation_candles,
                                        )
                                    )
                            except QuotaEmergencyError:
                                raise
                            except Exception as validation_error:
                                market_structure_first_touch_error = (
                                    f"{type(validation_error).__name__}: "
                                    f"{validation_error}"
                                )
                        if not role_policy_prereg_locked:
                            with request_stage_scope(
                                "ROLE_POLICY_COUNTERFACTUAL_VALIDATION"
                            ):
                                policy_evaluated_episodes = evaluate_policy_episodes(
                                    policy_episodes,
                                    server_time_ms=batch_context.server_time_ms,
                                    candle_provider=get_evaluation_candles,
                                )
                        outcome_evaluation_duration = time.perf_counter() - outcome_started
                    policy_validation_report = (
                        role_policy_prereg_locked_report(
                            metadata.get("datasetRole")
                        )
                        if role_policy_prereg_locked
                        else build_policy_validation_report(
                            policy_evaluated_episodes,
                            bootstrap_iterations=10_000,
                        )
                    )
                    snapshot_evaluation_changed = snapshot_outcome_records_changed(
                        snapshot_records_before_evaluation, snapshot_records,
                        run_snapshot_outcome_version,
                    )
                    snapshot_outcome_summary_data = snapshot_outcome_summary(
                        snapshot_records, run_snapshot_outcome_version
                    )
                    snapshot_outcome_summary_data["failedSymbolCount"] = len({
                        record["symbol"] for record in snapshot_records
                        if record.get("historicalOutcomeDataUnavailable")
                    })
                    tp_sl_summary_data = (
                        tp_sl_simulation_summary(
                            lifecycle_tp_sl_records, snapshot_tp_sl_records
                        ) if enable_tp_sl else None
                    )
                    run_status = (
                        "FAILED" if processed_points == 0
                        else "PARTIAL" if failed_points else "COMPLETED"
                    )
                except KeyboardInterrupt:
                    interrupted = True
                    outcome_summary_data = empty_historical_outcome_summary(history)
                    snapshot_outcome_summary_data = snapshot_outcome_summary(
                        snapshot_records, run_snapshot_outcome_version
                    )
                    tp_sl_summary_data = (
                        tp_sl_simulation_summary(
                            lifecycle_tp_sl_records, snapshot_tp_sl_records
                        ) if enable_tp_sl else None
                    )
                    run_status = "INTERRUPTED"
                    snapshot_evaluation_changed = False
        elapsed = previous_elapsed + time.monotonic() - run_started_monotonic
        quota_summary = (
            telemetry.finalize(run_dir) if telemetry is not None else None
        )
        parallel_execution_summary = {
            **parallel_config.to_dict(),
            "profileController": profile_controller.to_dict(),
            "endpointLimiter": limiter_registry.to_dict(),
        }
        final_candidate_variant_summary = candidate_variant_summary(
            candidate_variant_result
        )
        summary = build_backtest_summary(
            batch_context, history, timeline, failed_points, outcome_summary_data,
            request_metrics.snapshot(), metadata["modelMetadata"],
            snapshot_outcome_summary_data, tp_sl_summary_data, quota_summary,
            parallel_execution_summary, benchmark_scope,
            final_candidate_variant_summary,
        )
        final_parallel_config = parallel_config_with_post_entry_workers(
            (
                profile_controller.config
                if quota_mode == QUOTA_ADAPTIVE_PROBE else parallel_config
            ),
            post_entry_workers,
        )
        requires_finalization = (
            run_status == RUN_STATUS_COMPLETED
            and benchmark_scope != BENCHMARK_SCAN_ONLY
        )
        persisted_run_status = (
            RUN_STATUS_FINALIZING if requires_finalization else run_status
        )
        metadata = batch_metadata(
            batch_context, run_dir, run_started, persisted_run_status, timeline,
            historical_worker_config_from_parallel(final_parallel_config),
            metadata, request_metrics.snapshot(),
            parallel_config=final_parallel_config, quota_mode=quota_mode,
            telemetry_mode=telemetry_mode, benchmark_scope=benchmark_scope,
            profile_controller=profile_controller.to_dict(),
            quota_summary=quota_summary,
            pareto_selection_enabled=pareto_selection_enabled,
            post_entry_workers_source=post_entry_workers_source,
            dataset_id=dataset_id, dataset_role=dataset_role,
        )
        metadata["profileTransitionPoints"] = PROFILE_TRANSITION_POINTS
        metadata["configuredProfiles"] = {
            name: profile_config(name).to_dict() for name in PROFILE_ORDER
        }
        progress = build_batch_progress(
            run_dir.name, persisted_run_status, batch_context, timeline,
            progress.get("currentPointIndex", 0), progress.get("currentEffectiveTimeUtc"),
            elapsed, successful_durations, previous_elapsed,
            previous_successful_duration_total, previous_successful_point_count,
            bool(resume_directory), request_metrics.snapshot(),
        )
        progress.update({
            "quotaMode": quota_mode,
            "telemetryMode": telemetry_mode,
            "parallelProfile": final_parallel_config.profile_name,
            "nextParallelProfile": final_parallel_config.profile_name,
            "profileTransitionPoints": PROFILE_TRANSITION_POINTS,
            "profileController": profile_controller.to_dict(),
            "apiQuotaSummary": copy.deepcopy(quota_summary),
        })
        authoritative_timing_rows = {
            item["effectiveTimeUtc"]: item
            for item in timeline_journal.materialize_timeline(
                payload_store=payload_store
            )
        }
        for timeline_row in timeline:
            timing_row = authoritative_timing_rows.get(
                timeline_row.get("effectiveTimeUtc"), {}
            )
            for timing_key in (
                "retryAttemptHistory",
                "checkpointMetricsStatus",
                "pointDurationSeconds",
                "scanDurationSeconds",
                "lifecycleRebuildDurationSeconds",
                "candidateVariantRebuildDurationSeconds",
                "paretoSelectionRebuildDurationSeconds",
                "snapshotRebuildDurationSeconds",
                "tpSlRebuildDurationSeconds",
                "checkpointDurationSeconds",
                "postPointProcessingDurationSeconds",
                "pointWallDurationSeconds",
            ):
                if timing_key in timing_row:
                    timeline_row[timing_key] = copy.deepcopy(timing_row[timing_key])
            if isinstance(timing_row.get("summary"), dict):
                timeline_row.setdefault("summary", {}).update({
                    key: copy.deepcopy(value)
                    for key, value in timing_row["summary"].items()
                    if key.endswith("DurationSeconds")
                })
        write_timeline_checkpoint(
            run_dir, timeline, payload_store=payload_store
        )
        try:
            research_artifact = write_market_structure_memory_research_artifact(
                run_dir,
                timeline,
                lifecycle_history=history,
                payload_store=payload_store,
            )
            metadata["marketStructureResearchArtifact"] = {
                "status": "NOT_APPLICABLE" if research_artifact is None else "WRITTEN",
                "path": None if research_artifact is None else research_artifact.name,
            }
        except Exception as research_export_error:
            metadata["marketStructureResearchArtifact"] = {
                "status": "ERROR_SHADOW_ONLY",
                "path": None,
                "error": (
                    f"{type(research_export_error).__name__}: "
                    f"{research_export_error}"
                ),
            }
        try:
            validation_history = {
                **{
                    key: copy.deepcopy(value)
                    for key, value in history.items() if key != "signals"
                },
                "signals": [
                    LazyHydratedMappingView(record, payload_store)
                    for record in history.get("signals", [])
                    if isinstance(record, dict)
                ],
            }
            validation_artifacts = write_market_structure_validation_artifacts(
                run_dir,
                validation_history,
                first_touch_results=market_structure_first_touch_results,
                first_touch_source_error=(
                    market_structure_first_touch_error
                ),
            )
            metadata["marketStructureValidationArtifacts"] = {
                "status": (
                    "NOT_APPLICABLE"
                    if validation_artifacts is None else "WRITTEN"
                ),
                **(
                    {}
                    if validation_artifacts is None else {
                        "json": validation_artifacts["json"].name,
                        "macroCsv": validation_artifacts["macroCsv"].name,
                        "roleCsv": validation_artifacts["roleCsv"].name,
                        "hypothesisCsv": validation_artifacts[
                            "hypothesisCsv"
                        ].name,
                        "researchLifecycleN": validation_artifacts[
                            "researchLifecycleN"
                        ],
                        "downsideDefinitionStatus": validation_artifacts[
                            "downsideDefinitionStatus"
                        ],
                        "firstTouchSourceStatus": validation_artifacts[
                            "firstTouchSourceStatus"
                        ],
                    }
                ),
            }
        except Exception as validation_export_error:
            metadata["marketStructureValidationArtifacts"] = {
                "status": "ERROR_SHADOW_ONLY",
                "error": (
                    f"{type(validation_export_error).__name__}: "
                    f"{validation_export_error}"
                ),
            }
        if not interrupted and (
            snapshot_evaluation_changed
            or not artifact_exists(run_dir / "snapshot_outcomes.jsonl")
        ):
            write_snapshot_outcome_checkpoint(
                run_dir, snapshot_records, run_metadata=metadata,
                snapshot_outcome_version=run_snapshot_outcome_version,
                payload_store=payload_store,
            )
        write_json_file(
            run_dir / "snapshot_outcome_summary.json",
            snapshot_outcome_summary_data,
        )
        if enable_tp_sl:
            write_tp_sl_simulation_artifacts(
                run_dir, lifecycle_tp_sl_records, snapshot_tp_sl_records,
                tp_sl_summary_data, run_metadata=metadata,
                payload_store=payload_store,
            )
        write_compact_json_file(
            run_dir / "lifecycle_history.json",
            history,
            payload_store=payload_store,
            normalize_lifecycles=True,
        )
        write_compact_json_file(
            run_dir / LONG_LIFECYCLE_HISTORY_FILENAME,
            long_history,
            payload_store=payload_store,
            normalize_lifecycles=True,
        )
        write_role_policy_artifacts(
            run_dir,
            policy_episodes,
            evaluated_episodes=policy_evaluated_episodes,
            validation_report=policy_validation_report,
            payload_store=payload_store,
        )
        write_compact_candidate_variant_artifacts(
            run_dir, candidate_variant_result,
            common_filter_reference=metadata["modelMetadata"].get("configHash"),
            payload_store=payload_store,
        )
        if pareto_selection_enabled:
            write_pareto_artifacts(
                run_dir, pareto_result, pareto_first_touch_results,
                payload_store=payload_store,
            )
        write_json_file(run_dir / "backtest_summary.json", summary)
        write_json_file(run_dir / "run_metadata.json", metadata)
        write_json_file(run_dir / "progress.json", progress)
        payload_store.materialize_manifest(observed_point_count=len(timeline))
        if requires_finalization:
            execute_batch_finalization_stage(
                run_dir, metadata, progress, "MOVEMENT_VIABILITY",
                lambda: run_movement_viability(run_dir),
            )
            if mfe_path_analysis is not None:
                execute_batch_finalization_stage(
                    run_dir, metadata, progress, "MFE_PATH",
                    lambda: write_mfe_path_artifacts(run_dir, mfe_path_analysis),
                )
            execute_batch_finalization_stage(
                run_dir, metadata, progress, "PRE_ENTRY_MARKET_CONTEXT",
                lambda: run_pre_entry_market_context_artifacts(run_dir),
            )
        else:
            run_movement_viability(run_dir)
            if mfe_path_analysis is not None:
                write_mfe_path_artifacts(run_dir, mfe_path_analysis)

        # Stage 4 is a separate research pass. It starts only after the legacy
        # scan/evaluation outputs and quota summary are finalized, so research
        # requests cannot alter scanner point timing, profile transitions or
        # legacy request metrics. Due obligations are ACKed only after durable
        # feature artifact writes inside the collector.
        post_entry_chain_enabled = (
            enable_post_entry_collection
            and POST_ENTRY_CONFIG.enabled
            and post_entry_store is not None
            and run_status == "COMPLETED"
            and benchmark_scope != BENCHMARK_SCAN_ONLY
            and post_entry_repository.all()
        )
        if post_entry_chain_enabled:
            scan_start_ms = int(batch_context.effective_times_utc[0].timestamp() * 1000)
            scan_end_ms = int(batch_context.effective_times_utc[-1].timestamp() * 1000)
            for tracker in post_entry_repository.all():
                if not scan_start_ms <= tracker.entry_time_ms <= scan_end_ms:
                    raise RuntimeError(
                        "Post-entry tracker entryTime batch scan aralığı dışında: "
                        f"{tracker.lifecycle_id}={tracker.entry_time_ms}"
                    )
            post_entry_history_cache_lock = threading.Lock()
            with post_entry_collection_request_scope(
                final_parallel_config, run_id=run_dir.name,
                quota_seed=quota_summary, run_dir=run_dir,
                general_weight_limit_1m=(
                    DISCOVERED_FUTURES_WEIGHT_LIMIT_1M
                ),
            ) as research_scope:
                due_groups = group_due_obligations_by_symbol_and_time(
                    get_due_snapshot_obligations(
                        post_entry_repository, batch_context.server_time_ms
                    )
                )
                temporal_bounds_by_symbol = {}
                for symbol, analysis_time_ms, _ in due_groups:
                    previous_bounds = temporal_bounds_by_symbol.get(symbol)
                    temporal_bounds_by_symbol[symbol] = (
                        analysis_time_ms if previous_bounds is None else min(
                            previous_bounds[0], analysis_time_ms
                        ),
                        analysis_time_ms if previous_bounds is None else max(
                            previous_bounds[1], analysis_time_ms
                        ),
                    )
                temporal_prefetch = PostEntryTemporalPrefetch(
                    run_dir=run_dir,
                    mode=post_entry_cache_mode,
                    bounds_by_symbol=temporal_bounds_by_symbol,
                    funding_fetcher=get_funding_rate_history_range,
                    spot_fetcher=get_spot_klines_range,
                    spot_symbols=spot_catalog,
                    spot_aliases=SPOT_SYMBOL_ALIASES,
                    attestation_path=post_entry_cache_attestation,
                    passthrough_exceptions=(QuotaEmergencyError,),
                    expected_comparison_count=len(due_groups),
                    expected_comparison_keys={
                        f"{symbol}@{analysis_time_ms}"
                        for symbol, analysis_time_ms, _ in due_groups
                    },
                )

                def point_in_time_provider(symbol, analysis_time_ms):
                    with request_stage_scope("POST_ENTRY_COLLECTION"):
                        with post_entry_history_cache_lock:
                            history = market_structure_history_cache.get(symbol)
                        failed_through_ms = int(
                            (history or {}).get("historyFetchFailedThroughMs") or 0
                        )
                        needs_history_fetch = history is None or (
                            not market_structure_history_covers(history, analysis_time_ms)
                            and failed_through_ms < analysis_time_ms
                        )
                        if needs_history_fetch:
                            try:
                                requested_end_ms = max(
                                    int((history or {}).get("historyEndTimeMs") or 0),
                                    market_structure_history_end_ms,
                                    analysis_time_ms,
                                )
                                history = get_market_structure_backtest_history(
                                    symbol,
                                    market_structure_history_start_ms,
                                    requested_end_ms,
                                    next((
                                        int(item.get("onboardDate") or 0) or None
                                        for item in futures_catalog
                                        if item.get("symbol") == symbol
                                    ), None),
                                )
                            except QuotaEmergencyError:
                                raise
                            except RuntimeError:
                                # A resumed/frozen provider can contain a symbol that
                                # is no longer fetchable. The observation remains
                                # available, but its MarketStructure scope is
                                # explicitly the normal rolling fallback.
                                history = history or {
                                    "historyScope": MARKET_STRUCTURE_FULL_HISTORY_SCOPE,
                                    "warmupStartTimeMs": market_structure_history_start_ms,
                                    "historyEndTimeMs": analysis_time_ms,
                                    "historyCoverageThroughMs": 0,
                                    "historyCoverageByTimeframeMs": {"15m": 0, "1h": 0},
                                    "15m": [], "1h": [],
                                }
                                history["historyFetchFailedThroughMs"] = requested_end_ms
                            with post_entry_history_cache_lock:
                                market_structure_history_cache[symbol] = history
                        return build_post_entry_point_in_time_observation(
                            symbol, analysis_time_ms,
                            spot_symbols=spot_catalog,
                            spot_catalog_available=spot_catalog_available,
                            market_structure_history=history,
                            temporal_prefetch=temporal_prefetch,
                        )

                provider = PostEntryMarketDataProvider(
                    point_in_time_provider,
                    passthrough_exceptions=(QuotaEmergencyError,),
                )

                def collect_complete_post_entry_stage4():
                    try:
                        collection_summary = run_post_entry_collection_pass(
                            repository=post_entry_repository,
                            state_store=post_entry_store,
                            timeline=timeline,
                            provider=provider,
                            run_dir=run_dir,
                            scan_end_ms=scan_end_ms,
                            collection_as_of_ms=batch_context.server_time_ms,
                            thresholds={
                                "candidateEligibilityVersion": CANDIDATE_ELIGIBILITY_VERSION,
                                "minPriceChange1hPct": MIN_PRICE_CHANGE_1H_PCT,
                                "maxPriceChange1hPct": MAX_PRICE_CHANGE_1H_PCT,
                                "minAtrPct1h": MIN_ATR_PCT_1H,
                                "minRelativeVolume15m": MIN_RELATIVE_VOLUME_15M,
                                "minNormalizedMoveAtr": MIN_NORMALIZED_MOVE_ATR,
                                "oiMinSamples": OI_SAMPLE_COUNT,
                                "oiWindowMinMinutes": OI_WINDOW_MINIMUM_MINUTES,
                                "oiWindowMaxMinutes": OI_WINDOW_MAXIMUM_MINUTES,
                                "marketStructureConfigHash": MARKET_STRUCTURE_CONFIG.config_hash(),
                            },
                            request_counts=lambda: _post_entry_request_counts(research_scope),
                            max_workers=final_parallel_config.post_entry_workers,
                            enrich_timeline_reuse=(
                                POST_ENTRY_TIMELINE_REUSE_ENRICHMENT_ENABLED
                            ),
                            cancellation_token=research_scope.cancellation_token,
                            checkpoint_callback=research_scope.checkpoint,
                        )
                    except BaseException as collection_error:
                        try:
                            temporal_prefetch.finalize()
                        except Exception as finalize_error:
                            collection_error.add_note(
                                "Temporal prefetch finalize ayrıca başarısız oldu: "
                                f"{type(finalize_error).__name__}: {finalize_error}"
                            )
                        raise
                    else:
                        temporal_prefetch.finalize()
                    return validate_post_entry_collection_completion(
                        collection_summary
                    )

                execute_batch_finalization_stage(
                    run_dir, metadata, progress, "POST_ENTRY_STAGE_4",
                    collect_complete_post_entry_stage4,
                )

            # PHASE 1 — Universal 5m is an additive causal projection over the
            # existing canonical tracker universe and durable Stage-4 path. It
            # reuses the existing Binance 5m provider and never registers a
            # second lifecycle/scheduler. Research quota counters resume from
            # the Stage-4 artifact so 5m traffic remains observable in the same
            # isolated post-entry request accounting contract.
            with post_entry_collection_request_scope(
                final_parallel_config, run_id=run_dir.name,
                quota_seed=quota_summary, run_dir=run_dir,
                general_weight_limit_1m=DISCOVERED_FUTURES_WEIGHT_LIMIT_1M,
            ):
                with request_stage_scope("POST_ENTRY_UNIVERSAL_5M"):
                    execute_batch_finalization_stage(
                        run_dir, metadata, progress, "POST_ENTRY_UNIVERSAL_5M",
                        lambda: run_universal_5m_artifacts(
                            run_dir,
                            repository=post_entry_repository,
                            provider=get_micro_reversal_5m_klines,
                            as_of_time_ms=batch_context.server_time_ms,
                        ),
                    )
            if enable_first_touch_1m:
                from post_entry_research.first_touch_1m import run_first_touch_1m_artifacts

                with post_entry_collection_request_scope(
                    final_parallel_config, run_id=run_dir.name,
                    quota_seed=quota_summary, run_dir=run_dir,
                    general_weight_limit_1m=DISCOVERED_FUTURES_WEIGHT_LIMIT_1M,
                ):
                    with request_stage_scope("POST_ENTRY_FIRST_TOUCH_1M"):
                        execute_batch_finalization_stage(
                            run_dir, metadata, progress, "POST_ENTRY_FIRST_TOUCH_1M",
                            lambda: run_first_touch_1m_artifacts(
                                run_dir, repository=post_entry_repository,
                                dataset_id=metadata["datasetId"],
                                provider=get_v1_micro_1m_klines,
                                as_of_time_ms=batch_context.server_time_ms,
                            ),
                        )
            execute_batch_finalization_stage(
                run_dir, metadata, progress, "POST_ENTRY_STAGE_5",
                lambda: run_post_entry_stage5_artifacts(run_dir),
            )
            # PHASE 4 — event-scoped 1m causal X only. PRE_ENTRY_MARKET_CONTEXT
            # has already completed above; the Phase4 loader revalidates that
            # canonical dependency and never recomputes market context.
            with post_entry_collection_request_scope(
                final_parallel_config, run_id=run_dir.name,
                quota_seed=quota_summary, run_dir=run_dir,
                general_weight_limit_1m=DISCOVERED_FUTURES_WEIGHT_LIMIT_1M,
            ):
                with request_stage_scope("POST_ENTRY_V1_MICRO_1M"):
                    execute_batch_finalization_stage(
                        run_dir, metadata, progress, "POST_ENTRY_V1_MICRO_1M",
                        lambda: run_post_entry_phase4_v1_micro_artifacts(
                            run_dir, as_of_time_ms=batch_context.server_time_ms,
                            reuse_first_touch_1m=enable_first_touch_1m,
                        ),
                    )
            execute_batch_finalization_stage(
                run_dir, metadata, progress, "POST_ENTRY_STAGE_6",
                lambda: run_post_entry_stage6_artifacts(
                    run_dir, canonical_outcome_required=True
                ),
            )
            # PHASE 5 — future/execution Y only. Reads validated Phase4 micro X
            # + Universal5m + Stage5 and performs no market-data requests or Stage7 actions.
            execute_batch_finalization_stage(
                run_dir, metadata, progress, "POST_ENTRY_V1_EXECUTION_LABELS",
                lambda: run_post_entry_phase5_v1_execution_labels(run_dir),
            )

        # The micro pass is a separate additive replay. Its frozen 15m V0.2
        # producer reads the durable Full Post-Entry Feature Path, so scanner
        # eligibility loss cannot remove later reversal observations. The
        # timeline argument is only a compatibility fallback when that artifact
        # does not exist; production writes a separate V0.2 bridge sidecar.
        if (
            run_status == "COMPLETED"
            and benchmark_scope != BENCHMARK_SCAN_ONLY
            and enable_post_entry_collection
            and POST_ENTRY_CONFIG.enabled
        ):
            # PHASE 7 — one Universal5m-first source adapter is shared by the
            # legacy Q10 pass and the native completeness pass.  Canonical
            # Universal-covered boundaries are never silently refetched; only
            # genuinely uncovered 5m tail intervals may hit the existing
            # Binance provider.
            q10_5m_source = Q10FiveMinuteSource(
                run_dir, get_micro_reversal_5m_klines
            )
            with post_entry_collection_request_scope():
                with request_stage_scope("MICRO_REVERSAL"):
                    execute_batch_finalization_stage(
                        run_dir, metadata, progress, "MICRO_REVERSAL",
                        lambda: run_micro_reversal_research_pass(
                            timeline=timeline,
                            run_dir=run_dir,
                            provider=q10_5m_source,
                            outcome_as_of_time_ms=batch_context.server_time_ms,
                        ),
                    )
                with request_stage_scope("Q10_REVERSAL_NATIVE"):
                    execute_batch_finalization_stage(
                        run_dir, metadata, progress, "Q10_REVERSAL_NATIVE",
                        lambda: run_q10_reversal_native_artifacts(
                            run_dir, source=q10_5m_source,
                            as_of_time_ms=batch_context.server_time_ms,
                        ),
                    )

            # PHASE 8 — provenance only.  All required durable causal sources
            # (Stage4/5, Universal5m, Phase4 micro, Q10 native and canonical
            # Genesis/SR sources) have completed before this point.  This pass
            # performs no market-data requests and never reselects structural
            # context for later consumers.
            execute_batch_finalization_stage(
                run_dir, metadata, progress, "GENESIS_SR_PROVENANCE",
                lambda: run_phase8_genesis_sr_provenance_artifacts(run_dir),
            )

            # PHASE 11 — pure quality/missingness attestation only. Existing
            # durable sources are loaded/revalidated and projected; no producer,
            # provider, refetch, repair, or research-readiness policy is called.
            execute_batch_finalization_stage(
                run_dir, metadata, progress, "QUALITY_MISSINGNESS_ATTESTATION",
                lambda: run_phase11_quality_missingness_attestation(run_dir),
            )

        stage20_artifacts_enabled = (
            telemetry_mode != TELEMETRY_OFF
            or quota_mode != QUOTA_OBSERVE_ONLY
            or parallel_profile is not None
            or benchmark_scope != BENCHMARK_FULL_RUN
        )
        if stage20_artifacts_enabled:
            def write_stage20_benchmark():
                benchmark = build_parallel_benchmark(
                    scope=benchmark_scope, timeline=timeline,
                    telemetry_summary=quota_summary or {},
                    profile_controller=profile_controller.to_dict(),
                    configured_profiles={
                        name: config.to_dict() for name, config in PARALLEL_PROFILES.items()
                    },
                    run_status=run_status, total_duration_seconds=elapsed,
                    outcome_duration_seconds=outcome_evaluation_duration,
                    tp_sl_duration_seconds=tp_sl_evaluation_duration,
                    post_entry_duration_seconds=(
                        ((metadata.get("finalization") or {}).get("stages") or {})
                        .get("POST_ENTRY_STAGE_4", {})
                        .get("durationSeconds")
                    ),
                )
                write_json_file(run_dir / "parallel_benchmark.json", benchmark)
                return benchmark

            if requires_finalization:
                execute_batch_finalization_stage(
                    run_dir, metadata, progress, "PARALLEL_BENCHMARK",
                    write_stage20_benchmark,
                )
            else:
                write_stage20_benchmark()
        # Final payload-store materialization must happen before Phase-0 sealing
        # so the run-wide catalog observes the final existing Storage-2.0 store.
        payload_store.materialize_manifest(observed_point_count=len(timeline))
        if requires_finalization:
            execute_batch_finalization_stage(
                run_dir, metadata, progress, "PHASE_0_ARTIFACT_SEAL",
                lambda: seal_completed_run_artifacts(
                    run_dir,
                    precommit_validator=lambda: {
                        "validatedPayloadReferenceCount": validate_run_artifact_references(
                            run_dir, payload_store=payload_store
                        )
                    },
                ),
            )
            persist_batch_finalization_state(
                run_dir, metadata, progress,
                run_status=RUN_STATUS_COMPLETED,
            )
        print(
            f"Mod: {BATCH_HISTORICAL_MODE}\nPoint count: {len(timeline)}\n"
            f"Snapshot hit: {summary['snapshotHitCount']}\n"
            f"Unique lifecycle signal: {summary['uniqueLifecycleSignalCount']}\n"
            f"Run klasörü: {run_dir}"
        )
        return 130 if interrupted else 1 if run_status == "FAILED" else 0
    finally:
        if telemetry is not None and not getattr(telemetry, "_closed", False) and run_dir is not None:
            try:
                telemetry.finalize(run_dir)
            except Exception:
                pass
        if ACTIVE_REQUEST_METRICS is request_metrics:
            ACTIVE_REQUEST_METRICS = None
        if ACTIVE_RATE_LIMIT_TELEMETRY is telemetry:
            ACTIVE_RATE_LIMIT_TELEMETRY = None
        if ACTIVE_ENDPOINT_LIMITERS is limiter_registry:
            ACTIVE_ENDPOINT_LIMITERS = None
        ACTIVE_PARALLEL_PROFILE_NAME = "P0"
        ACTIVE_HISTORICAL_CANDLE_CACHE = previous_historical_candle_cache
        release_batch_lock(lock_path)
        if run_dir is None and not runs_root_existed:
            try:
                BACKTEST_RUNS_PATH.rmdir()
            except OSError:
                pass


def write_historical_run_artifacts(run_directory, analysis_context, scanned_at, summary,
                                   rejection_summary, results, signals, outcome_summary_data,
                                   snapshot_outcomes=None, snapshot_outcome_summary_data=None,
                                   lifecycle_tp_sl_records=None, snapshot_tp_sl_records=None,
                                   tp_sl_summary_data=None):
    run_id = run_directory.name
    model_metadata = build_model_metadata()
    metadata = {
        "runId": run_id, "mode": HISTORICAL_MODE,
        "modelMetadata": model_metadata,
        "requestedAnalysisTimeUtc": analysis_context.requested_time_utc.isoformat(timespec="seconds"),
        "effectiveAnalysisTimeUtc": analysis_context.effective_time_utc.isoformat(timespec="seconds"),
        "effectiveAnalysisTimeMs": analysis_context.effective_time_ms,
        "serverTimeAtRunUtc": datetime.fromtimestamp(analysis_context.server_time_ms / 1000, timezone.utc).isoformat(timespec="seconds"),
        "timezone": analysis_context.timezone_name, "maxHistoricalAgeDays": MAX_HISTORICAL_AGE_DAYS,
        "dataSourceMode": "POINT_IN_TIME",
        "historicalUniversePolicy": "CURRENT_CATALOG_FILTERED_BY_LISTING_DATES",
        "outcomePolicy": "FUTURE_DATA_USED_ONLY_AFTER_SIGNAL_GENERATION",
        "signalDirection": LONG, "status": "COMPLETED",
        "marketStructureResearchVersion": MARKET_STRUCTURE_RESEARCH_VERSION,
        "marketStructureResearchSemanticManifestHash": (
            MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH
        ),
        "marketStructureResearchConfigHash": (
            MARKET_STRUCTURE_RESEARCH_CONFIG.config_hash()
        ),
        "marketStructureResearchFeatureFlags": {
            "HISTORICAL_STRUCTURE_CONTEXT_ENABLED": (
                MARKET_STRUCTURE_RESEARCH_CONFIG.historical_structure_context_enabled
            ),
            "MACRO_STRUCTURE_MEMORY_ENABLED": (
                MARKET_STRUCTURE_RESEARCH_CONFIG.macro_structure_memory_enabled
            ),
            "ROLE_LIFECYCLE_RESEARCH_ENABLED": (
                MARKET_STRUCTURE_RESEARCH_CONFIG.role_lifecycle_research_enabled
            ),
            "SHADOW_DIRECTIONAL_V2_ENABLED": (
                MARKET_STRUCTURE_RESEARCH_CONFIG.shadow_directional_v2_enabled
            ),
            "HISTORICAL_LEVEL_REGISTRY_ENABLED": (
                MARKET_STRUCTURE_RESEARCH_CONFIG.historical_level_registry_enabled
            ),
        },
        "historicalContextVersion": HISTORICAL_CONTEXT_VERSION,
        "historicalLevelRegistryVersion": HISTORICAL_LEVEL_REGISTRY_VERSION,
        "historicalLevelRegistrySemanticManifestHash": (
            HISTORICAL_LEVEL_REGISTRY_SEMANTIC_MANIFEST_HASH
        ),
        "macroStructureMemoryVersion": MACRO_STRUCTURE_MEMORY_VERSION,
        "roleLifecycleVersion": ROLE_LIFECYCLE_VERSION,
        "recentStructureLookbackDays": (
            MARKET_STRUCTURE_RESEARCH_CONFIG.recent_structure_lookback_days
        ),
        "macro1hMaxLookbackDays": (
            MARKET_STRUCTURE_RESEARCH_CONFIG.macro_1h_max_lookback_days
        ),
        "historicalLevelRegistry1hLookbackDays": (
            MARKET_STRUCTURE_RESEARCH_CONFIG
            .historical_level_registry_1h_lookback_days
        ),
        "macro4hHistoryPolicy": MARKET_STRUCTURE_RESEARCH_CONFIG.macro_4h_history_policy,
        "historicalMinCoverageDays": (
            MARKET_STRUCTURE_RESEARCH_CONFIG.historical_min_coverage_days
        ),
        "macroQualificationVersion": MACRO_QUALIFICATION_VERSION,
    }
    outcome_output = {
        "runId": run_id,
        "modelMetadataRef": build_model_metadata_ref(model_metadata),
        "effectiveAnalysisTimeUtc": analysis_context.effective_time_utc.isoformat(timespec="seconds"),
        "outcomeEvaluationCutoffUtc": datetime.fromtimestamp(analysis_context.server_time_ms / 1000, timezone.utc).isoformat(timespec="seconds"),
        "summary": outcome_summary_data,
        "signals": signals,
    }
    scan_output = {
        "scannedAt": scanned_at, "analysisContext": analysis_context.to_dict(),
        "modelMetadataRef": build_model_metadata_ref(model_metadata),
        "filters": scan_filters(), "summary": summary,
        "rejectionSummary": rejection_summary, "results": results,
        "views": build_long_entry_views(results),
    }
    single_timeline = [{
        "effectiveTimeUtc": analysis_context.effective_time_utc.isoformat(
            timespec="seconds"
        ),
        "status": "COMPLETED",
        "candidateObservations": [copy.deepcopy(item) for item in results],
        "uncertainSymbols": [],
    }]
    _, long_history = rebuild_long_lifecycles(
        single_timeline, continuity_grace_steps=0
    )
    policy_history = {"signals": [
        {**copy.deepcopy(signal), "lifecycleStatus": "ACTIVE_AT_RANGE_END"}
        for signal in signals
    ]}
    policy_episodes = rebuild_policy_episodes(
        single_timeline, canonical_history=policy_history
    )
    metadata["longEntryArtifacts"] = {
        "canonicalCandidateObservationVersion": CANDIDATE_OBSERVATION_VERSION,
        "prod4ManifestVersion": PROD_4_FILTER_MANIFEST_VERSION,
        "prod4ManifestHash": PROD_4_FILTER_MANIFEST_HASH,
        "prod4EnforcementSwitchVersion": PROD_4_ENFORCEMENT_SWITCH_VERSION,
        "prod4EnforcementEnabled": PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED,
        "longLifecycleVersion": LONG_LIFECYCLE_VERSION,
        "longEntryViewsVersion": LONG_ENTRY_VIEWS_VERSION,
        "longEntryViewsManifestHash": LONG_ENTRY_VIEWS_MANIFEST_HASH,
        "scanViewsField": "scan_results.json.views",
        "longLifecycleHistory": LONG_LIFECYCLE_HISTORY_FILENAME,
        "canonicalOutcomeTrackingUnchanged": True,
        "reverseShortSourceUniverseUnchanged": True,
        "rolePolicyObservations": "role_policy_observations.jsonl",
        "rolePolicyEpisodes": "role_policy_episodes.jsonl",
        "rolePolicyValidation": "role_policy_validation.json",
    }
    write_json_file(run_directory / "run_metadata.json", metadata)
    write_json_file(run_directory / "scan_results.json", scan_output)
    write_json_file(run_directory / "outcome_results.json", outcome_output)
    write_json_file(
        run_directory / LONG_LIFECYCLE_HISTORY_FILENAME, long_history
    )
    write_role_policy_artifacts(
        run_directory,
        policy_episodes,
        validation_report={
            "validationStatus": "PENDING_EXTENDED_POLICY_PATH",
            "enforcementAllowed": False,
            "episodeN": len(policy_episodes),
            "hypotheses": {},
        },
    )
    if any(isinstance(item.get("marketStructureResearch"), dict) for item in results):
        signal_by_symbol = {
            item.get("symbol"): item for item in signals
            if isinstance(item, dict) and item.get("symbol") is not None
        }
        research_export_items = []
        for item in results:
            export_item = copy.deepcopy(item)
            signal = signal_by_symbol.get(item.get("symbol"), {})
            for field in ("signalId", "signalTimeMs", "signalTimeUtc"):
                if export_item.get(field) is None and signal.get(field) is not None:
                    export_item[field] = signal[field]
            research_export_items.append(export_item)
        try:
            write_text_atomic(
                run_directory / "market_structure_memory_research.csv",
                build_market_structure_memory_research_csv(research_export_items),
            )
            metadata["marketStructureResearchArtifact"] = {
                "status": "WRITTEN",
                "path": "market_structure_memory_research.csv",
            }
        except Exception as research_export_error:
            metadata["marketStructureResearchArtifact"] = {
                "status": "ERROR_SHADOW_ONLY",
                "path": None,
                "error": (
                    f"{type(research_export_error).__name__}: "
                    f"{research_export_error}"
                ),
            }
        write_json_file(run_directory / "run_metadata.json", metadata)
    if snapshot_outcomes is not None:
        write_snapshot_outcome_checkpoint(
            run_directory, snapshot_outcomes, run_metadata=metadata,
            snapshot_outcome_version=SNAPSHOT_OUTCOME_VERSION,
        )
        write_json_file(
            run_directory / "snapshot_outcome_summary.json",
            snapshot_outcome_summary_data or snapshot_outcome_summary(snapshot_outcomes),
        )
    if lifecycle_tp_sl_records is not None or snapshot_tp_sl_records is not None:
        write_tp_sl_simulation_artifacts(
            run_directory, lifecycle_tp_sl_records or [],
            snapshot_tp_sl_records or [], tp_sl_summary_data,
            run_metadata=metadata,
        )



def _reset_outcome_record_for_evaluation(record):
    cloned = copy.deepcopy(record)
    signal_time_ms = int(cloned["signalTimeMs"])
    contract = create_outcome_contract(signal_time_ms - 1)
    contract["signalDirection"] = cloned.get("signalDirection", LONG)
    cloned.update({
        "outcomes": contract["outcomes"],
        "excursions": contract["excursions"],
        "outcomeSummary": contract["outcomeSummary"],
        "outcomeTrackingStatus": OUTCOME_PENDING,
    })
    cloned.pop("historicalOutcomeDataUnavailable", None)
    return cloned


def _source_artifact_hashes(run_dir):
    run_dir = Path(run_dir)
    names = (
        "run_metadata.json", "timeline_journal.jsonl",
        "point_checkpoint_metrics.jsonl", "timeline.jsonl",
        "lifecycle_history.json",
        "snapshot_outcomes.jsonl", "lifecycle_tp_sl_simulations.jsonl",
        "snapshot_tp_sl_simulations.jsonl",
    )
    result = {}
    for name in names:
        path = run_dir / name
        if artifact_exists(path):
            resolved = resolve_artifact_path(path, require_exists=True)
            result[name] = (
                logical_artifact_sha256(path)
                if name.endswith(".jsonl")
                else hashlib.sha256(resolved.read_bytes()).hexdigest()
            )
    candidate_root = run_dir / "candidate_variants"
    if candidate_root.exists():
        for path in sorted(candidate_root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(run_dir).as_posix()
            result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    pareto_root = run_dir / "pareto_selection"
    if pareto_root.exists():
        for path in sorted(pareto_root.rglob("*")):
            if path.is_file():
                relative = path.relative_to(run_dir).as_posix()
                result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    payload_root = run_dir / "research_payload_store"
    if payload_root.exists():
        for path in sorted(payload_root.rglob("*")):
            if path.is_file() and path.name != ".store.lock":
                relative = path.relative_to(run_dir).as_posix()
                result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def create_evaluation_benchmark_directory(source_run_dir, profile_name):
    root = BACKTEST_RUNS_PATH / "evaluation_benchmarks"
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    base = f"{Path(source_run_dir).name}__{profile_name}__{stamp}"
    candidate = root / base
    index = 0
    while candidate.exists():
        index += 1
        candidate = root / f"{base}__run-{index:03d}"
    candidate.mkdir()
    return candidate


def run_evaluation_only_benchmark(
        source_run_directory, server_time_ms, *, parallel_profile="P0",
        quota_mode=QUOTA_FIXED_PROFILE, telemetry_mode=TELEMETRY_FULL_TRACE):
    """Re-evaluate completed source artifacts without rerunning the scanner."""
    global ACTIVE_RATE_LIMIT_TELEMETRY, ACTIVE_ENDPOINT_LIMITERS
    global ACTIVE_PARALLEL_PROFILE_NAME

    source_run = Path(source_run_directory).resolve()
    metadata = load_json_file(source_run / "run_metadata.json", None)
    if not isinstance(metadata, dict):
        raise ValueError("EVALUATION_ONLY source run metadata bulunamadı.")
    if metadata.get("mode") != BATCH_HISTORICAL_MODE:
        raise ValueError("EVALUATION_ONLY yalnız BATCH_HISTORICAL run kabul eder.")
    if metadata.get("status") != "COMPLETED":
        raise ValueError("EVALUATION_ONLY yalnız COMPLETED run kabul eder.")
    if int(metadata.get("failedPointCount") or 0) != 0:
        raise ValueError("EVALUATION_ONLY failed point içeren run kabul etmez.")
    if metadata.get("runStorage", {}).get("schemaVersion") != RUN_STORAGE_SCHEMA_VERSION:
        raise ValueError(
            "EVALUATION_ONLY yalnız storage schema 2.0 append-only journal "
            "run kabul eder. Faz 1 artifact'i için yeni backtest başlatın."
        )
    TimelineJournal(source_run, create=False).replay(recover_tail=False)
    validate_artifact_storage_contract(metadata.get("artifactStorage"))
    source_payload_store = ResearchPayloadStore(source_run, create=False)
    validate_run_artifact_references(
        source_run, payload_store=source_payload_store
    )

    profile_name = normalize_profile_name(parallel_profile)
    if profile_name == "P3":
        raise ValueError(
            "P3 EVALUATION_ONLY için doğrudan başlatılamaz; önce P2 güvenli doğrulanmalıdır."
        )
    config = profile_config(profile_name)
    quota_mode = normalize_quota_mode(quota_mode)
    telemetry_mode = normalize_telemetry_mode(telemetry_mode)
    output_dir = create_evaluation_benchmark_directory(source_run, profile_name)
    output_payload_store = ResearchPayloadStore(output_dir, create=True)
    output_payload_store.checkpoint_manifest()
    lock_path = acquire_batch_lock(output_dir.name)
    telemetry = RateLimitTelemetry(
        telemetry_mode=telemetry_mode, quota_mode=quota_mode,
        run_id=output_dir.name,
    )
    registry = EndpointConcurrencyRegistry(config)
    before_hashes = _source_artifact_hashes(source_run)
    started = time.monotonic()
    try:
        ACTIVE_RATE_LIMIT_TELEMETRY = telemetry
        ACTIVE_ENDPOINT_LIMITERS = registry
        ACTIVE_PARALLEL_PROFILE_NAME = profile_name
        telemetry.attach_run_directory(output_dir)
        telemetry.set_runtime_context(
            profile_name=profile_name, point_index=None, stage="EVALUATION_ONLY"
        )

        history = load_json_file(
            source_run / "lifecycle_history.json", {"signals": []}
        )
        lifecycle_records = [
            _reset_outcome_record_for_evaluation(
                source_payload_store.rehome_copy(
                    materialize_lifecycle_record(
                        record, source_payload_store, mode="FULL"
                    ),
                    output_payload_store,
                )
            )
            for record in history.get("signals", [])
        ]
        snapshot_version = resolve_run_snapshot_outcome_version(metadata, resume=True)
        snapshot_records = [
            _reset_outcome_record_for_evaluation(record)
            for record in read_snapshot_outcomes(
                source_run / "snapshot_outcomes.jsonl",
                payload_store=source_payload_store,
                hydrate=False,
            )
        ]
        snapshot_records = [
            source_payload_store.rehome_copy(record, output_payload_store)
            for record in snapshot_records
        ]
        source_candidate_bundle = load_candidate_variant_artifacts(source_run)
        if source_candidate_bundle is not None:
            source_candidate_bundle = source_payload_store.rehome_copy(
                source_candidate_bundle, output_payload_store
            )
        candidate_histories = {}
        candidate_record_sets = {}
        if source_candidate_bundle is not None:
            for variant_id, source_history in source_candidate_bundle["histories"].items():
                evaluated_history = copy.deepcopy(source_history)
                evaluated_history["signals"] = [
                    _reset_outcome_record_for_evaluation(
                        materialize_lifecycle_record(
                            record, output_payload_store, mode="FULL"
                        ) if is_normalized_lifecycle_record(record) else record
                    )
                    for record in source_history.get("signals", [])
                ]
                candidate_histories[variant_id] = evaluated_history
                candidate_record_sets[f"candidate:{variant_id}"] = (
                    evaluated_history["signals"]
                )
        source_pareto_bundle = None
        pareto_result = None
        pareto_first_touch_results = []
        if validate_pareto_metadata(metadata):
            source_pareto_bundle = load_pareto_artifacts(source_run)
            if source_pareto_bundle is None:
                raise ParetoSelectionError(
                    "Stage 21 metadata mevcut fakat Pareto artifact ailesi eksik."
                )
            source_pareto_bundle = source_payload_store.rehome_copy(
                source_pareto_bundle, output_payload_store
            )
            pareto_result = pareto_result_from_loaded_bundle(source_pareto_bundle)
            pareto_first_touch_results = build_pending_first_touch_results(
                pareto_result
            )
        model_metadata = copy.deepcopy(metadata.get("modelMetadata") or {})
        metadata_ref = build_model_metadata_ref(
            model_metadata, snapshot_outcome_version=snapshot_version
        )
        lifecycle_tp_sl = rebuild_tp_sl_simulations(
            lifecycle_records, TP_SL_UNIVERSE_LIFECYCLE, [], metadata_ref
        )
        snapshot_tp_sl = rebuild_tp_sl_simulations(
            snapshot_records, TP_SL_UNIVERSE_SNAPSHOT, [], metadata_ref
        )
        mfe_path_analysis = None
        with evaluation_candle_cache_scope():
            tp_started = time.monotonic()
            evaluate_tp_sl_simulation_sets(
                {
                    TP_SL_UNIVERSE_LIFECYCLE: lifecycle_tp_sl,
                    TP_SL_UNIVERSE_SNAPSHOT: snapshot_tp_sl,
                },
                server_time_ms,
                max_workers=config.tp_sl_workers,
            )
            tp_duration = time.monotonic() - tp_started
            outcome_started = time.monotonic()
            with snapshot_outcome_evaluation_scope(snapshot_records):
                lifecycle_summary = evaluate_historical_outcomes(
                    lifecycle_records, server_time_ms,
                    max_workers=config.outcome_workers,
                )
            if candidate_record_sets:
                evaluate_outcome_record_sets(
                    candidate_record_sets, server_time_ms,
                    max_workers=config.outcome_workers,
                )
                with request_stage_scope("OUTCOME_EVALUATION"):
                    mfe_path_analysis = build_mfe_path_analysis(
                        candidate_histories, server_time_ms, get_evaluation_candles
                    )
            if source_pareto_bundle is not None:
                with request_stage_scope("OUTCOME_EVALUATION"):
                    pareto_first_touch_results = evaluate_first_touch_results(
                        pareto_first_touch_results, server_time_ms,
                        get_evaluation_candles,
                    )
            outcome_duration = time.monotonic() - outcome_started
        snapshot_summary = snapshot_outcome_summary(
            snapshot_records, snapshot_version
        )
        tp_summary = tp_sl_simulation_summary(lifecycle_tp_sl, snapshot_tp_sl)
        quota_summary = telemetry.finalize(output_dir)
        elapsed = time.monotonic() - started
        benchmark = build_parallel_benchmark(
            scope=BENCHMARK_EVALUATION_ONLY,
            timeline=[], telemetry_summary=quota_summary,
            profile_controller={
                "currentProfile": profile_name,
                "transitionPoints": PROFILE_TRANSITION_POINTS,
                "profileTransitions": [],
            },
            configured_profiles={
                name: value.to_dict() for name, value in PARALLEL_PROFILES.items()
            },
            run_status="COMPLETED", total_duration_seconds=elapsed,
            outcome_duration_seconds=outcome_duration,
            tp_sl_duration_seconds=tp_duration,
        )
        candidate_evaluation_summary = None
        if source_candidate_bundle is not None:
            candidate_evaluation_summary = write_compact_candidate_variant_evaluation_artifacts(
                output_dir, source_candidate_bundle, candidate_histories,
                payload_store=output_payload_store,
            )
        output_metadata = {
            "mode": BENCHMARK_EVALUATION_ONLY,
            "status": RUN_STATUS_FINALIZING,
            "sourceRun": str(source_run),
            "sourceRunId": source_run.name,
            "sourceModelMetadata": model_metadata,
            "parallelExecution": config.to_dict(),
            "quotaMode": quota_mode,
            "telemetryMode": telemetry_mode,
            "stage20Version": STAGE20_VERSION,
            "apiQuotaTelemetryVersion": API_QUOTA_TELEMETRY_VERSION,
            "parallelProfileVersion": PARALLEL_PROFILE_VERSION,
            "quotaBenchmarkVersion": QUOTA_BENCHMARK_VERSION,
            "serverTimeMs": int(server_time_ms),
            "startedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sourceArtifactsImmutable": before_hashes == _source_artifact_hashes(source_run),
            "artifactStorage": artifact_storage_contract(),
            "artifactCatalog": artifact_catalog_contract(),
            "runStorage": {
                "schemaVersion": RUN_STORAGE_SCHEMA_VERSION,
                "sourceTimelineJournal": TIMELINE_JOURNAL_FILENAME,
                "lifecycleStorageSchemaVersion": LIFECYCLE_STORAGE_SCHEMA_VERSION,
            },
        }
        if source_candidate_bundle is not None:
            output_metadata["candidateVariantEvaluationIncluded"] = True
            output_metadata["candidateVariantSummary"] = copy.deepcopy(
                candidate_evaluation_summary
            )
        if source_pareto_bundle is not None:
            output_metadata.update({
                "paretoSelectionEngineVersion": PARETO_SELECTION_ENGINE_VERSION,
                "paretoSelectionConfigHash": pareto_selection_config_hash(),
                "paretoSelectionEvaluationIncluded": True,
            })
        write_json_file(output_dir / "run_metadata.json", output_metadata)
        if source_candidate_bundle is not None:
            run_movement_viability(output_dir)
            if mfe_path_analysis is not None:
                write_mfe_path_artifacts(output_dir, mfe_path_analysis)
        if source_pareto_bundle is not None:
            write_pareto_artifacts(
                output_dir, pareto_result, pareto_first_touch_results,
                artifact_mode=BENCHMARK_EVALUATION_ONLY,
                source_run_id=source_run.name,
                payload_store=output_payload_store,
            )
        write_json_file(output_dir / "lifecycle_outcome_summary.json", lifecycle_summary)
        write_json_file(output_dir / "snapshot_outcome_summary.json", snapshot_summary)
        write_json_file(output_dir / "tp_sl_simulation_summary.json", tp_summary)
        write_json_file(output_dir / "parallel_benchmark.json", benchmark)
        write_json_file(
            output_dir / "lifecycle_outcomes.json",
            output_payload_store.compact_copy({
                "summary": lifecycle_summary, "signals": lifecycle_records,
            }),
        )
        write_snapshot_outcome_checkpoint(
            output_dir, snapshot_records,
            run_metadata={"modelMetadata": model_metadata},
            snapshot_outcome_version=snapshot_version,
            payload_store=output_payload_store,
        )
        write_tp_sl_simulation_artifacts(
            output_dir, lifecycle_tp_sl, snapshot_tp_sl, tp_summary,
            run_metadata={"modelMetadata": model_metadata},
            payload_store=output_payload_store,
        )
        output_payload_store.materialize_manifest(
            observed_point_count=int(metadata.get("processedPointCount") or 0)
        )
        try:
            phase0_result = seal_completed_run_artifacts(
                output_dir,
                precommit_validator=lambda: {
                    "validatedPayloadReferenceCount": validate_run_artifact_references(
                        output_dir, payload_store=output_payload_store
                    )
                },
            )
            if before_hashes != _source_artifact_hashes(source_run):
                raise RuntimeError("EVALUATION_ONLY source artifact değiştirdi.")
        except Exception as phase0_error:
            output_metadata["status"] = RUN_STATUS_FINALIZATION_FAILED
            output_metadata["artifactCatalogFinalization"] = {
                "status": "FAILED",
                "error": {
                    "type": type(phase0_error).__name__,
                    "message": str(phase0_error),
                },
            }
            write_json_file(output_dir / "run_metadata.json", output_metadata)
            raise
        output_metadata["status"] = RUN_STATUS_COMPLETED
        output_metadata["sourceArtifactsImmutable"] = True
        output_metadata["artifactCatalogFinalization"] = {
            "status": "COMPLETED", "result": phase0_result,
        }
        write_json_file(output_dir / "run_metadata.json", output_metadata)
        print(f"EVALUATION_ONLY run klasörü: {output_dir}")
        return 0
    finally:
        if not getattr(telemetry, "_closed", False):
            try:
                telemetry.finalize(output_dir)
            except Exception:
                pass
        if ACTIVE_RATE_LIMIT_TELEMETRY is telemetry:
            ACTIVE_RATE_LIMIT_TELEMETRY = None
        if ACTIVE_ENDPOINT_LIMITERS is registry:
            ACTIVE_ENDPOINT_LIMITERS = None
        ACTIVE_PARALLEL_PROFILE_NAME = "P0"
        release_batch_lock(lock_path)

def main(argv=None):
    args = parse_arguments(argv)
    batch_values = (args.from_time, args.to_time, args.step)
    worker_values = (args.ticker_workers, args.funding_workers, args.analysis_workers)
    post_entry_worker_value = args.post_entry_workers
    if args.first_touch_1m and not (all(batch_values) or args.resume):
        print("--first-touch-1m yalnız batch veya resume modunda kullanılabilir.", file=sys.stderr)
        return 1
    stage20_values = (
        args.quota_mode, args.telemetry_mode, args.parallel_profile,
        args.profile_transition_points, args.benchmark_scope, args.evaluation_run,
    )
    if args.resume and (args.at or any(batch_values)):
        print("--resume, --at veya --from/--to/--step ile birlikte kullanılamaz.", file=sys.stderr)
        return 1
    if args.at and any(batch_values):
        print("--at, --from/--to/--step ile birlikte kullanılamaz.", file=sys.stderr)
        return 1
    if args.evaluation_run and (args.resume or args.at or any(batch_values)):
        print("--evaluation-run diğer çalışma modlarıyla birlikte kullanılamaz.", file=sys.stderr)
        return 1
    if any(value is not None for value in stage20_values[:-1]) and not (
        all(batch_values) or args.resume or args.evaluation_run
    ):
        print("Kota/profil seçenekleri yalnız batch, resume veya evaluation-run modunda kullanılabilir.", file=sys.stderr)
        return 1
    if any(batch_values) and not all(batch_values):
        print("Batch modunda --from, --to ve --step birlikte verilmelidir.", file=sys.stderr)
        return 1
    # Preserve the frozen Stage-20 diagnostic precedence: an explicitly
    # invalid transition interval is a malformed runtime setting even when a
    # later-required batch provenance argument is also absent.
    if (
        args.profile_transition_points is not None
        and args.profile_transition_points != PROFILE_TRANSITION_POINTS
    ):
        print(
            "Stage 20 ayar hatası: "
            f"--profile-transition-points tam olarak {PROFILE_TRANSITION_POINTS} olmalıdır.",
            file=sys.stderr,
        )
        return 1
    if all(batch_values) and args.dataset_role is None:
        print(
            "Batch modunda --dataset-role zorunludur; örneğin "
            "--dataset-role UNTOUCHED_VALIDATION.",
            file=sys.stderr,
        )
        return 1
    if (
        all(batch_values)
        and args.dataset_role in CLEAN_GIT_LINEAGE_DATASET_ROLES
    ):
        commit_sha = get_code_commit_sha()
        working_tree_dirty = get_working_tree_dirty()
        if commit_sha is None or working_tree_dirty is not False:
            print(
                f"{args.dataset_role} için temiz Git lineage zorunludur: "
                "geçerli codeCommitSha bulunmalı ve workingTreeDirty=false olmalıdır.",
                file=sys.stderr,
            )
            return 1
    if (args.dataset_id is not None or args.dataset_role is not None) and not (
        all(batch_values) or args.resume
    ):
        print("--dataset-id/--dataset-role yalnız batch veya resume modunda kullanılabilir.", file=sys.stderr)
        return 1
    if (
        any(value is not None for value in worker_values)
        or post_entry_worker_value is not None
    ) and not (all(batch_values) or args.resume):
        print("Worker seçenekleri yalnız batch veya resume modunda kullanılabilir.", file=sys.stderr)
        return 1
    try:
        worker_override = build_historical_worker_config(*worker_values) \
            if any(value is not None for value in worker_values) else None
    except ValueError as error:
        print(f"Worker ayarı hatası: {error}", file=sys.stderr)
        return 1
    try:
        if post_entry_worker_value is not None:
            parallel_config_with_post_entry_workers(
                profile_config("P0"), post_entry_worker_value
            )
    except ValueError as error:
        print(f"Worker ayarı hatası: {error}", file=sys.stderr)
        return 1
    try:
        quota_mode_value = normalize_quota_mode(args.quota_mode or QUOTA_OBSERVE_ONLY)
        telemetry_mode_value = normalize_telemetry_mode(
            args.telemetry_mode or TELEMETRY_SUMMARY
        )
        parallel_profile_value = normalize_profile_name(args.parallel_profile or "P0")
        transition_points_value = (
            args.profile_transition_points
            if args.profile_transition_points is not None
            else PROFILE_TRANSITION_POINTS
        )
        if transition_points_value != PROFILE_TRANSITION_POINTS:
            raise ValueError(
                f"--profile-transition-points tam olarak {PROFILE_TRANSITION_POINTS} olmalıdır."
            )
        benchmark_scope_value = normalize_scope(
            args.benchmark_scope
            or (BENCHMARK_EVALUATION_ONLY if args.evaluation_run else BENCHMARK_FULL_RUN)
        )
        if args.evaluation_run and benchmark_scope_value != BENCHMARK_EVALUATION_ONLY:
            raise ValueError("--evaluation-run yalnız EVALUATION_ONLY scope ile kullanılabilir.")
    except ValueError as error:
        print(f"Stage 20 ayar hatası: {error}", file=sys.stderr)
        return 1
    print("Binance Futures momentum taraması başlatıldı...")
    try:
        server_time_ms = get_server_time()
        if args.evaluation_run:
            return run_evaluation_only_benchmark(
                args.evaluation_run, server_time_ms,
                parallel_profile=parallel_profile_value,
                quota_mode=quota_mode_value,
                telemetry_mode=telemetry_mode_value,
            )
        if args.resume:
            batch_context, resume_directory, resume_metadata = load_batch_resume_context(
                args.resume, server_time_ms
            )
            if worker_override is not None:
                worker_override = build_historical_worker_config(
                    *worker_values, metadata=resume_metadata
                )
            if worker_override is None and not any(
                value is not None for value in (
                    args.quota_mode, args.telemetry_mode, args.parallel_profile,
                    args.profile_transition_points, args.benchmark_scope,
                    args.post_entry_workers, args.post_entry_cache_mode,
                    args.post_entry_cache_attestation, args.first_touch_1m,
                    args.dataset_id, args.dataset_role,
                )
            ):
                return run_batch_historical(
                    batch_context, resume_directory=resume_directory, enable_tp_sl=True,
                    enable_post_entry_collection=True,
                )
            return run_batch_historical(
                batch_context, resume_directory=resume_directory,
                worker_config=worker_override, enable_tp_sl=True,
                quota_mode=args.quota_mode, telemetry_mode=args.telemetry_mode,
                parallel_profile=args.parallel_profile,
                profile_transition_points=transition_points_value,
                benchmark_scope=args.benchmark_scope,
                enable_post_entry_collection=True,
                post_entry_workers=args.post_entry_workers,
                post_entry_cache_mode=args.post_entry_cache_mode,
                post_entry_cache_attestation=args.post_entry_cache_attestation,
                dataset_id=args.dataset_id, dataset_role=args.dataset_role,
                enable_first_touch_1m=args.first_touch_1m,
            )
        if all(batch_values):
            batch_context = build_batch_analysis_context(
                args.from_time, args.to_time, args.step, args.timezone, server_time_ms
            )
            return run_batch_historical(
                batch_context, worker_config=worker_override, enable_tp_sl=True,
                quota_mode=quota_mode_value, telemetry_mode=telemetry_mode_value,
                parallel_profile=parallel_profile_value,
                profile_transition_points=transition_points_value,
                benchmark_scope=benchmark_scope_value,
                enable_post_entry_collection=True,
                post_entry_workers=args.post_entry_workers,
                post_entry_cache_mode=args.post_entry_cache_mode,
                post_entry_cache_attestation=args.post_entry_cache_attestation,
                dataset_id=args.dataset_id, dataset_role=args.dataset_role,
                enable_first_touch_1m=args.first_touch_1m,
            )
        analysis_context = build_analysis_context(args.at, args.timezone, server_time_ms)
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        print(f"Analiz zamanı hatası: {error}", file=sys.stderr)
        return 1
    if analysis_context.mode == HISTORICAL_MODE and not HISTORICAL_DATA_ADAPTERS_ENABLED:
        print_analysis_context(analysis_context)
        print("Tarihsel zaman doğrulandı fakat tarihsel veri adaptörleri henüz etkin değil.", file=sys.stderr)
        print("Aşama 2 tamamlandıktan sonra historical scan çalıştırılabilir.", file=sys.stderr)
        return 1
    if analysis_context.mode == HISTORICAL_MODE:
        print_analysis_context(analysis_context)
    try:
        analysis_cutoff_time_ms = (
            analysis_context.effective_time_ms
            if analysis_context.mode == HISTORICAL_MODE
            else analysis_context.server_time_ms
        )
        research_listing_start_by_symbol = {}
        if analysis_context.mode == HISTORICAL_MODE:
            if MARKET_STRUCTURE_RESEARCH_CONFIG.extended_history_enabled:
                research_catalog = get_exchange_symbols()
                active_symbols = historical_symbols_from_catalog(
                    research_catalog, analysis_context.effective_time_ms
                )
                research_listing_start_by_symbol = {
                    str(item.get("symbol")): int(item.get("onboardDate") or 0)
                    for item in research_catalog
                    if item.get("symbol") and int(item.get("onboardDate") or 0) > 0
                }
            else:
                active_symbols = get_historical_symbols(
                    analysis_context.effective_time_ms
                )
            all_tickers = []
            hourly_cache = {}
            failed_snapshot_symbols = 0
            with ThreadPoolExecutor(max_workers=CONCURRENT_WORKERS) as executor:
                futures = {
                    executor.submit(build_historical_ticker, symbol, analysis_context.effective_time_ms): symbol
                    for symbol in active_symbols
                }
                for future in as_completed(futures):
                    symbol = futures[future]
                    try:
                        ticker, hourly_klines = future.result()
                    except Exception as error:
                        failed_snapshot_symbols += 1
                        print(f"{symbol}: tarihsel 1 saatlik veri alınamadı: {error}", file=sys.stderr)
                        continue
                    if ticker is not None:
                        all_tickers.append(ticker)
                        hourly_cache[symbol] = hourly_klines
        else:
            if MARKET_STRUCTURE_RESEARCH_CONFIG.extended_history_enabled:
                research_catalog = get_exchange_symbols()
                active_symbols = active_symbols_from_catalog(research_catalog)
                research_listing_start_by_symbol = {
                    str(item.get("symbol")): int(item.get("onboardDate") or 0)
                    for item in research_catalog
                    if item.get("symbol") and int(item.get("onboardDate") or 0) > 0
                }
            else:
                active_symbols = get_active_symbols()
            all_tickers = get_all_tickers()
            hourly_cache = {}
            failed_snapshot_symbols = 0
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        print(f"Kritik başlangıç hatası: {error}", file=sys.stderr)
        return 1
    candidates = [ticker for ticker in all_tickers if ticker.get("symbol") in active_symbols
                  and float(ticker.get("quoteVolume", 0)) >= MIN_QUOTE_VOLUME_24H]
    for ticker in candidates:
        listing_start_ms = research_listing_start_by_symbol.get(ticker.get("symbol"))
        if listing_start_ms is not None:
            ticker["_marketStructureListingStartMs"] = int(listing_start_ms)
    candidates.sort(key=lambda item: float(item["quoteVolume"]), reverse=True)
    if analysis_context.mode == HISTORICAL_MODE:
        funding_rates = {}
        funding_data_available = True
        with ThreadPoolExecutor(max_workers=CONCURRENT_WORKERS) as executor:
            futures = {executor.submit(get_historical_funding_rate, ticker["symbol"], analysis_context.effective_time_ms): ticker["symbol"]
                       for ticker in candidates}
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    funding_rates[symbol] = future.result()
                except RuntimeError as error:
                    print(f"{symbol}: tarihsel funding alınamadı: {error}", file=sys.stderr)
                    funding_rates[symbol] = None
    else:
        try:
            funding_rates = get_all_funding_rates()
            funding_data_available = True
        except RuntimeError as error:
            print(f"Funding verisi alınamadı, funding olmadan devam ediliyor: {error}", file=sys.stderr)
            funding_rates = {}
            funding_data_available = False
    try:
        spot_symbols = get_spot_symbols()
        spot_universe_available = True
    except RuntimeError as error:
        print(f"Spot sembol verisi alınamadı, spot doğrulaması olmadan devam ediliyor: {error}", file=sys.stderr)
        spot_symbols = set()
        spot_universe_available = False
    scanned_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    results, failed_symbols = [], failed_snapshot_symbols
    live_operation_rvol_values = []
    uncertain_symbols = set()
    rejection_summary = {
        "insufficient15mData": 0, "priceChangeTooLow": 0, "priceChangeTooHigh": 0,
        "rvolTooLow": 0, "oiUnavailable": 0, "hourlyDataInsufficient": 0,
        "atrPct1hTooLow": 0, "normalizedMoveTooLow": 0, "oiWindowMisaligned": 0,
    }
    prefilter_passed_symbols = 0
    hourly_analyzed_symbols = 0
    with ThreadPoolExecutor(max_workers=CONCURRENT_WORKERS) as executor:
        futures = {
            executor.submit(analyze_symbol, ticker, funding_rates.get(ticker["symbol"]),
                            analysis_cutoff_time_ms, scanned_at, spot_symbols, funding_data_available,
                            spot_universe_available, analysis_context.mode == HISTORICAL_MODE,
                            hourly_cache.get(ticker["symbol"]), None): ticker["symbol"] for ticker in candidates
        }
        for future in as_completed(futures):
            future_symbol = futures[future]
            try:
                item = future.result()
            except Exception as error:
                failed_symbols += 1
                uncertain_symbols.add(future_symbol)
                print(f"Beklenmeyen worker hatası: {error}", file=sys.stderr)
                continue
            if analysis_context.mode != HISTORICAL_MODE and isinstance(item, dict):
                raw_operation = item.get("_liveOperationRaw")
                operation_rvol = (
                    raw_operation.get("rvol15m")
                    if isinstance(raw_operation, dict)
                    else item.pop("_liveOperationRvol15m", None)
                )
                if (
                    isinstance(operation_rvol, (int, float))
                    and not isinstance(operation_rvol, bool)
                    and math.isfinite(float(operation_rvol))
                ):
                    live_operation_rvol_values.append(float(operation_rvol))
            if item and "error" in item:
                failed_symbols += 1
                uncertain_symbols.add(item["symbol"])
                print(item["error"], file=sys.stderr)
            elif item and "uncertain" in item:
                reason = item["uncertain"]
                rejection_summary[reason] = rejection_summary.get(reason, 0) + 1
                uncertain_symbols.add(item["symbol"])
                prefilter_passed_symbols += item["prefilterPassed"]
                hourly_analyzed_symbols += item["hourlyAnalyzed"]
            elif item and "rejected" in item:
                reason = item["rejected"]
                rejection_summary[reason] = rejection_summary.get(reason, 0) + 1
                prefilter_passed_symbols += item["prefilterPassed"]
                hourly_analyzed_symbols += item["hourlyAnalyzed"]
            elif item:
                results.append(item)
                prefilter_passed_symbols += 1
                hourly_analyzed_symbols += 1
    if analysis_context.mode != HISTORICAL_MODE:
        enrich_live_operation_results(results, live_operation_rvol_values)
    results.sort(key=lambda item: (item["signalStatus"] != "CONFIRMED", -item["score"],
                                   -item["normalizedMove1h"], -item["relativeVolume15m"]))
    if analysis_context.mode == HISTORICAL_MODE:
        event_counts = {"NEW": 0, "UPDATED": 0, "UPGRADED": 0, "DOWNGRADED": 0, "UNCHANGED": 0, "EXPIRED": 0}
        outcome_stats = {"evaluatedHorizons": 0, "completedSignals": 0, "pendingSignals": 0, "failedSymbols": 0}
        for item in results:
            item["signalEvent"] = "HISTORICAL_SNAPSHOT"
        historical_signals = build_historical_signals(results)
        historical_snapshot_outcomes = build_single_historical_snapshot_outcomes(
            results, analysis_context, historical_signals
        )
        historical_lifecycle_tp_sl = rebuild_tp_sl_simulations(
            historical_signals, TP_SL_UNIVERSE_LIFECYCLE,
            model_metadata_ref=build_model_metadata_ref(),
        )
        historical_snapshot_tp_sl = rebuild_tp_sl_simulations(
            historical_snapshot_outcomes, TP_SL_UNIVERSE_SNAPSHOT,
            model_metadata_ref=build_model_metadata_ref(),
        )
        with evaluation_candle_cache_scope():
            with snapshot_outcome_evaluation_scope(historical_snapshot_outcomes):
                historical_outcome_summary_data = evaluate_historical_outcomes(
                    historical_signals, analysis_context.server_time_ms
                )
            evaluate_tp_sl_simulation_sets(
                {
                    TP_SL_UNIVERSE_LIFECYCLE: historical_lifecycle_tp_sl,
                    TP_SL_UNIVERSE_SNAPSHOT: historical_snapshot_tp_sl,
                },
                analysis_context.server_time_ms,
            )
        historical_snapshot_outcome_summary_data = snapshot_outcome_summary(
            historical_snapshot_outcomes
        )
        historical_tp_sl_summary_data = tp_sl_simulation_summary(
            historical_lifecycle_tp_sl, historical_snapshot_tp_sl
        )
        historical_snapshot_outcome_summary_data["failedSymbolCount"] = len({
            record["symbol"] for record in historical_snapshot_outcomes
            if record.get("historicalOutcomeDataUnavailable")
        })
        outcome_stats = {
            "evaluatedHorizons": historical_outcome_summary_data["evaluatedHorizonCount"],
            "completedSignals": historical_outcome_summary_data["completedSignalCount"],
            "pendingSignals": historical_outcome_summary_data["pendingSignalCount"],
            "failedSymbols": historical_outcome_summary_data["failedSymbolCount"],
        }
        run_directory = create_historical_run_directory(analysis_context.effective_time_utc)
    else:
        current_prices = {ticker["symbol"]: float(ticker["lastPrice"]) for ticker in all_tickers}
        try:
            current_tickers = {ticker["symbol"]: ticker for ticker in get_all_tickers()}
            current_prices.update({symbol: float(ticker["lastPrice"]) for symbol, ticker in current_tickers.items()})
            for item in results:
                current_ticker = current_tickers.get(item["symbol"])
                if current_ticker is None:
                    continue
                current_price = float(current_ticker["lastPrice"])
                item["currentPrice"] = current_price
                item["lastPrice"] = current_price
                item["distanceFromSignalPct"] = (current_price - item["signalPrice"]) / item["signalPrice"] * 100
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            print(f"Güncel fiyatlar yenilenemedi: {error}", file=sys.stderr)
        try:
            event_counts = update_signal_lifecycle(results, scanned_at, uncertain_symbols, current_prices)
        except (OSError, RuntimeError) as error:
            print(f"Sinyal yaşam döngüsü yazılamadı: {error}", file=sys.stderr)
            event_counts = {"NEW": 0, "UPDATED": 0, "UPGRADED": 0, "DOWNGRADED": 0, "UNCHANGED": 0, "EXPIRED": 0}
            for item in results:
                item.setdefault("signalId", None)
                item.setdefault("signalEvent", "UNAVAILABLE")
        try:
            update_long_signal_lifecycle(results, scanned_at, uncertain_symbols)
        except (OSError, RuntimeError, ValueError) as error:
            print(f"LONG yaşam döngüsü yazılamadı: {error}", file=sys.stderr)
            for item in results:
                item.setdefault("longSignalId", None)
                item.setdefault("longSignalEvent", "UNAVAILABLE")
        try:
            outcome_stats = update_pending_outcomes(analysis_context.server_time_ms)
        except (OSError, RuntimeError) as error:
            print(f"Outcome geçmişi güncellenemedi: {error}", file=sys.stderr)
            outcome_stats = {"evaluatedHorizons": 0, "completedSignals": 0, "pendingSignals": 0, "failedSymbols": 0}
        try:
            sync_outcomes_to_results(results)
        except (OSError, RuntimeError) as error:
            print(f"Outcome sonuçları eşitlenemedi: {error}", file=sys.stderr)
        try:
            update_live_role_policy_tracking(
                results, scanned_at, analysis_context.server_time_ms
            )
        except QuotaEmergencyError:
            # The causal path is written before outcome requests. Role-policy
            # OBSERVE must never suppress the scanner result on quota failure.
            print(
                "Role policy outcome takibi kota nedeniyle ertelendi.",
                file=sys.stderr,
            )
        except (OSError, KeyError, TypeError, ValueError, RuntimeError) as error:
            print(
                f"Role policy OBSERVE takibi güncellenemedi: {error}",
                file=sys.stderr,
            )
    summary = {
        "activeSymbols": len(active_symbols), "volumeFilteredSymbols": len(candidates),
        "submittedSymbols": len(candidates), "prefilterPassedSymbols": prefilter_passed_symbols,
        "hourlyAnalyzedSymbols": hourly_analyzed_symbols, "analyzedSymbols": hourly_analyzed_symbols,
        "failedSymbols": failed_symbols,
        "matchedSymbols": len(results), "watchSymbols": sum(item["signalStatus"] == "WATCH" for item in results),
        "confirmedSymbols": sum(item["signalStatus"] == "CONFIRMED" for item in results),
        "longEligibleSymbols": sum(
            isinstance(item.get("longEligibility"), dict)
            and item["longEligibility"].get("eligible") is True
            for item in results
        ),
        "longSuppressedSymbols": sum(
            isinstance(item.get("longEligibility"), dict)
            and item["longEligibility"].get("eligible") is False
            for item in results
        ),
        "spotValidatedSymbols": sum(item["spotRvol15m"] is not None for item in results),
        "marketStructureAvailableSymbols": sum(
            item.get("marketStructureStatus") == MARKET_STRUCTURE_STATUS_AVAILABLE
            for item in results
        ),
        "marketStructurePartialSymbols": sum(
            item.get("marketStructureStatus") == MARKET_STRUCTURE_STATUS_PARTIAL
            for item in results
        ),
        "marketStructureUnavailableSymbols": sum(
            item.get("marketStructureStatus") == MARKET_STRUCTURE_STATUS_UNAVAILABLE
            for item in results
        ),
        "newSignals": event_counts["NEW"], "updatedSignals": event_counts["UPDATED"],
        "upgradedSignals": event_counts["UPGRADED"], "downgradedSignals": event_counts["DOWNGRADED"],
        "unchangedSignals": event_counts["UNCHANGED"], "expiredSignals": event_counts["EXPIRED"],
        "evaluatedOutcomeHorizons": outcome_stats["evaluatedHorizons"],
        "completedOutcomeSignals": outcome_stats["completedSignals"],
        "pendingOutcomeSignals": outcome_stats["pendingSignals"],
        "failedOutcomeSymbols": outcome_stats["failedSymbols"],
    }
    if analysis_context.mode == HISTORICAL_MODE:
        try:
            write_historical_run_artifacts(
                run_directory, analysis_context, scanned_at, summary, rejection_summary,
                results, historical_signals, historical_outcome_summary_data,
                historical_snapshot_outcomes,
                historical_snapshot_outcome_summary_data,
                historical_lifecycle_tp_sl, historical_snapshot_tp_sl,
                historical_tp_sl_summary_data,
            )
        except (OSError, RuntimeError) as error:
            print(f"Tarihsel run artifact'leri yazılamadı: {error}", file=sys.stderr)
            return 1
        print_historical_results(analysis_context, run_directory, summary, historical_outcome_summary_data)
    else:
        print_results(summary, results)
        write_results_json(scanned_at, analysis_context, summary, rejection_summary, results)
    return 0


if __name__ == "__main__":
    sys.exit(main())
