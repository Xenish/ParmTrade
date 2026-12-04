"""Stage-4 Full Post-Entry Feature Path collector.

The collector is deliberately market-provider agnostic.  Main/orchestrator injects
point-in-time acquisition; this module owns scheduler orchestration, provenance,
artifact-before-ACK ordering, resume reconciliation and deterministic ordering.
"""
from __future__ import annotations

import copy
import heapq
import json
import math
from collections import defaultdict, deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping

from parallel_profiles import MAX_POST_ENTRY_WORKERS

from feature_snapshot import (
    FEATURE_SNAPSHOT_CORE_VERSION, FEATURE_SNAPSHOT_FIELDS,
    FEATURE_SNAPSHOT_PRE_ENTRY_FIELDS,
    find_forbidden_future_paths, validate_feature_snapshot_core,
)

from .acquisition import (
    PostEntryCancellationToken, PostEntryCollectionCancelledError,
    PostEntryCollectionIrrecoverableError, PostEntryMarketDataProvider,
    acquire_post_entry_observation,
)
from .artifact_conflicts import assert_no_numbered_conflict_copies
from .artifacts import (
    ArtifactIdentityConflict, PostEntryFeatureArtifactStore,
    PostEntryMarketStructureArtifactStore,
)
from .collection_summary import build_collection_summary
from .eligibility import (
    evaluate_snapshot_scanner_eligibility, evaluate_snapshot_threshold_membership,
    validate_snapshot_scanner_eligibility,
)
from .market_structure_snapshot import (
    LEGACY_POST_ENTRY_MARKET_STRUCTURE_PROJECTION,
    MARKET_STRUCTURE_SUMMARY_VERSION,
    PREVIOUS_ACTIVE_TRANSITIONS_SUMMARY_VERSION,
    PREVIOUS_ACTIVE_NEAREST_SUMMARY_VERSION,
    PREVIOUS_LIQUIDITY_SUMMARY_VERSION,
    POST_ENTRY_MARKET_STRUCTURE_PROJECTION,
    build_market_structure_raw_record, build_market_structure_ref,
    build_post_entry_market_structure_summary,
    _raw_record_from_summary,
    market_structure_summary_from_raw_record,
    validate_post_entry_market_structure_summary,
)
from .market_structure_temporal import (
    MARKET_STRUCTURE_TEMPORAL_KEYS, is_market_structure_temporal_key,
)
from market_structure_research.payload_store import (
    ResearchPayloadStore,
    validate_artifact_storage_contract,
)
from .durability import fsync_parent_directory
from .config import DEFAULT_POST_ENTRY_CONFIG
from .models import build_lifecycle_plan, build_path_snapshot_id, build_snapshot_identity
from .target_aware_structure import (
    build_target_aware_structure, validate_target_aware_structure,
)
from .downside_target_aware_structure import (
    build_downside_target_aware_structure,
    validate_downside_target_aware_structure,
)
from .scheduler import (
    get_due_snapshot_obligations, group_due_obligations_by_symbol_and_time,
    required_tail_replay_end_ms,
)
from .tracker import TRACKER_ACTIVE, TRACKER_INCOMPLETE, PostEntryTrackerRepository
from .version import POST_ENTRY_ENGINE_VERSION, POST_ENTRY_SCHEMA_VERSION

OBSERVATION_TIMELINE_REUSE = "TIMELINE_REUSE"
OBSERVATION_POINT_IN_TIME_FETCH = "POINT_IN_TIME_FETCH"
FEATURE_PATH_FILENAME = "post_entry_feature_path.jsonl"
MARKET_STRUCTURE_RAW_FILENAME = "post_entry_market_structure_raw.jsonl"
COLLECTION_PROGRESS_FILENAME = "post_entry_collection_progress.json"
COLLECTION_SUMMARY_FILENAME = "post_entry_collection_summary.json"

_COMMON_RESULT_FEATURE_FIELDS = (
    "quoteVolume24h", "priceChange24hPct", "priceChange1hPct",
    "atrPct1h", "smaAtrPct1h", "atr14_1h", "smaAtr14_1h",
    "normalizedMove1h", "ema20_1h", "ema50_1h", "emaDistanceAtr", "trend1h",
    "relativeVolume15m", "rvolBasis", "rvolCandleOpenTime",
    "breakoutCandleRvol15m", "breakoutCandleOpenTime",
    "takerBuyShare15mPct", "takerBuyShare1hPct", "cvdProxy1hQuote",
    "cvdDeltaRatio1hPct", "cvdDirection", "takerDeltaDirection",
    "openInterestChange1hPct", "openInterestOldest", "openInterestLatest",
    "openInterestValueOldest", "openInterestValueLatest",
    "openInterestLatestTimestamp", "openInterestCutoffTime",
    "openInterestWindowMinutes", "fundingRatePct", "oiDataAvailable",
    "oiNow", "oi15mAgo", "oi30mAgo", "oiReturn15m", "absOiReturn15m",
    "oiDirection", "oiAcceleration15",
    "fundingDataAvailable", "spotDataAvailable", "timeAlignmentAvailable",
    "excessVolatilityRisk", "buyerAbsorptionRisk", "leverageOnlyMove",
    "breakout", "breakoutLevel", "breakoutHolding", "barsSinceBreakout",
    "breakoutFreshness", "breakoutObservationWindow", "breakoutAttempts",
    "initialVisibleBreakoutAttempt", "latestBreakoutAttempt",
    "initialBreakoutLevel", "latestBreakoutLevel", "initialSetupHolding",
    "latestBreakoutAttemptHolding", "breakoutAttemptCount", "retestCount",
    "breakoutExtensionAtr", "spotSymbol", "spotRvol15m", "spotConfirmation",
    "spotDataQuality", "spotPairAvailable", "spotObservationAvailable",
    "spotUnavailableReason", "spotContextState", "spotRvol15mNow",
    "spotRvol15m15mAgo", "futuresRvol15mNow", "futuresRvol15m15mAgo",
    "spotFuturesRvolSpread", "spotFuturesRvolSpreadDelta15",
    "positioningScenario", "positioningScore",
    "analysisPrice", "currentPrice", "signalCandleOpenTime", "signalCandleCloseTime",
    "dataQuality",
)
_DERIVED_RESEARCH_FIELDS = (
    "legacyScore", "scoreBreakdown", "setupType",
    "scores", "scoreDetails", "scoreVersion", "decisionScoreVersion",
    "opportunityType", "opportunityTags", "opportunityReasonCodes",
    "classificationQuality", "opportunityClassificationVersion",
    "marketPhaseCandidate", "marketPhase", "marketPhaseReasonCodes",
    "phaseConfirmationCount", "marketPhaseVersion", "targetAwareStructure",
    "downsideTargetAwareStructure",
)


class PostEntryCollectionIntegrityError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class PostEntryGroupWorkItem:
    sequence_index: int
    symbol: str
    analysis_time_ms: int
    obligations: tuple
    remaining_obligations: tuple
    existing_rows: tuple
    timeline_result: Mapping | None


@dataclass(frozen=True, slots=True)
class PostEntryFetchResult:
    work_item: PostEntryGroupWorkItem
    observation: dict | None
    observation_source: str | None
    irrecoverable_error: PostEntryCollectionIrrecoverableError | None = None


def _atomic_write_json(path: str | Path, payload: Mapping) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    encoded = json.dumps(
        dict(payload), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
    ).encode("utf-8") + b"\n"
    with temporary.open("wb") as handle:
        handle.write(encoded)
        handle.flush()
        import os
        os.fsync(handle.fileno())
    import os
    os.replace(temporary, path)
    fsync_parent_directory(path)


def _analysis_time_from_row(row: Mapping) -> int | None:
    value = row.get("effectiveTimeMs")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raw = row.get("effectiveTimeUtc")
    if not isinstance(raw, str):
        return None
    try:
        return int(datetime.fromisoformat(raw).timestamp() * 1000)
    except ValueError:
        return None


def build_timeline_result_index(timeline) -> dict[tuple[str, int], dict]:
    index: dict[tuple[str, int], dict] = {}
    for row in timeline or []:
        if row.get("status") != "COMPLETED":
            continue
        row_time = _analysis_time_from_row(row)
        for result in row.get("matchedResults") or []:
            symbol = result.get("symbol")
            analysis_time = result.get("signalTimeMs")
            if not isinstance(analysis_time, int) or isinstance(analysis_time, bool):
                analysis_time = row_time
            if not isinstance(symbol, str) or analysis_time is None:
                continue
            key = (symbol, analysis_time)
            existing = index.get(key)
            if existing is not None and existing != result:
                raise PostEntryCollectionIntegrityError(
                    f"Timeline aynı symbol/time için farklı matched result içeriyor: {key}"
                )
            index[key] = copy.deepcopy(result)
    return index


def _timeline_latest_bar(result: Mapping) -> tuple[dict[str, object], list[str], str]:
    open_time = result.get("signalCandleOpenTime")
    close_time = result.get("signalCandleCloseTime")
    close = result.get("analysisPrice")
    low = None
    observations = result.get("breakoutObservationWindow")
    if isinstance(observations, list):
        for item in reversed(observations):
            if isinstance(item, Mapping) and item.get("closeTime") == close_time:
                low = item.get("low")
                break
    bar = {
        "openTimeMs": open_time,
        "closeTimeMs": close_time,
        "open": None,
        "high": None,
        "low": low,
        "close": close,
        "volume": None,
        "quoteVolume": None,
    }
    return bar, ["TIMELINE_REUSE_FULL_BAR_NOT_PERSISTED"], "PARTIAL"


def _project_result_features(result: Mapping, *, analysis_time_ms: int) -> dict[str, object]:
    # Timeline reuse must expose the exact same Stage-2 core *shape* as a point-in-time
    # fetch.  Legacy timeline rows did not persist a few internal-only fields (full
    # candle shape and OI sample count), so those remain explicit None and make the
    # projected core PARTIAL rather than silently disappearing from the contract.
    features = {field: None for field in FEATURE_SNAPSHOT_FIELDS}
    features.update({
        "featureCoreVersion": FEATURE_SNAPSHOT_CORE_VERSION,
        "symbol": result.get("symbol"),
        "analysisTimeMs": analysis_time_ms,
        "analysisPrice": copy.deepcopy(result.get("analysisPrice")),
        "currentPrice": copy.deepcopy(result.get("currentPrice")),
        "signalCandleOpenTime": copy.deepcopy(result.get("signalCandleOpenTime")),
        "signalCandleCloseTime": copy.deepcopy(result.get("signalCandleCloseTime")),
    })
    for key in _COMMON_RESULT_FEATURE_FIELDS:
        if key in FEATURE_SNAPSHOT_FIELDS:
            features[key] = copy.deepcopy(result.get(key))

    # Stage-2 internal availability metadata was not all persisted in legacy JSON.
    window = result.get("openInterestWindowMinutes")
    oi_change = result.get("openInterestChange1hPct")
    features["oiChangeAvailable"] = bool(
        isinstance(oi_change, (int, float)) and not isinstance(oi_change, bool)
        and isinstance(window, (int, float)) and 55 <= float(window) <= 65
    )
    features["oiSampleCount"] = None

    observation_window = result.get("breakoutObservationWindow")
    if isinstance(observation_window, list):
        latest_observation = next((
            item for item in reversed(observation_window)
            if isinstance(item, Mapping)
            and item.get("closeTime") == result.get("signalCandleCloseTime")
        ), None)
        if latest_observation is not None:
            features["latestLow"] = copy.deepcopy(latest_observation.get("low"))

    # The legacy matched result's analysisPrice is the canonical close of the
    # signal candle.  Stage-11 observation-window fixtures may contain a stale
    # or synthetic close, so do not create two truths for the same T0 bar.
    features["latestClose"] = copy.deepcopy(result.get("analysisPrice"))

    missing = list(result.get("missingFeatures") or [])
    for field in (
        "oiSampleCount", "latestOpen", "latestHigh", "candleRange",
        "upperWickRatio", "lowerWickRatio", "closeLocation",
    ):
        if features.get(field) is None and field not in missing:
            missing.append(field)
    if features.get("latestLow") is None and "latestLow" not in missing:
        missing.append("latestLow")
    if features.get("latestClose") is None and "latestClose" not in missing:
        missing.append("latestClose")
    if features.get("oiChangeAvailable") is False and "openInterestChange1hPct" not in missing:
        missing.append("openInterestChange1hPct")
    if features.get("fundingDataAvailable") is False and "fundingRatePct" not in missing:
        missing.append("fundingRatePct")
    if features.get("spotDataAvailable") is False and result.get("spotDataQuality") != "NOT_APPLICABLE":
        if "spotRvol15m" not in missing:
            missing.append("spotRvol15m")
    if features.get("timeAlignmentAvailable") is False and "spotTimeAlignment" not in missing:
        missing.append("spotTimeAlignment")

    features["dataQuality"] = "PARTIAL"
    features["missingFeatures"] = list(dict.fromkeys(missing))
    validate_feature_snapshot_core(features)
    return features


def project_timeline_result_to_observation(
    result: Mapping,
    *,
    analysis_time_ms: int,
    market_structure_config_hash: str,
) -> dict[str, object]:
    if result.get("symbol") is None:
        raise PostEntryCollectionIntegrityError("Timeline result symbol eksik.")
    bar, bar_reasons, bar_quality = _timeline_latest_bar(result)
    shadow = {
        "marketStructure": copy.deepcopy(result.get("marketStructure")),
        "marketStructureStatus": result.get("marketStructureStatus") or "UNAVAILABLE",
        "marketStructureQualityReasons": copy.deepcopy(
            result.get("marketStructureQualityReasons") or []
        ),
        "marketStructureError": result.get("marketStructureError"),
    }
    feature_core = _project_result_features(result, analysis_time_ms=analysis_time_ms)
    overall = result.get("dataQuality") if result.get("dataQuality") in {"COMPLETE", "PARTIAL"} else "PARTIAL"
    quality_reasons = list(bar_reasons)
    if shadow["marketStructureStatus"] != "AVAILABLE":
        quality_reasons.extend(shadow["marketStructureQualityReasons"] or ["MARKET_STRUCTURE_UNAVAILABLE"])
        overall = "PARTIAL"
    # A timeline row never persisted full OHLCV. Preserve exact no-request reuse
    # and state that limitation explicitly instead of fabricating prices/volume.
    if bar_quality != "COMPLETE":
        overall = "PARTIAL"
    artifact_missing = [
        f"latestClosed15mBar.{field}"
        for field in _latest_bar_missing_fields(bar)
    ]
    missing = list(dict.fromkeys(
        list(feature_core.get("missingFeatures") or [])
        + list(result.get("missingFeatures") or [])
        + artifact_missing
    ))
    return {
        "featureCore": feature_core,
        "derived": {key: copy.deepcopy(result.get(key)) for key in _DERIVED_RESEARCH_FIELDS},
        "latestClosed15mBar": bar,
        "marketStructureShadow": shadow,
        "dataQuality": overall,
        "missingFeatures": missing,
        "qualityReasons": list(dict.fromkeys(quality_reasons)),
        "qualityByFamily": {
            "price": result.get("dataQuality") or "PARTIAL",
            "momentum": result.get("dataQuality") or "PARTIAL",
            "volume": result.get("dataQuality") or "PARTIAL",
            "orderFlow": result.get("dataQuality") or "PARTIAL",
            "oi": "COMPLETE" if result.get("oiDataAvailable") else "PARTIAL",
            "funding": "COMPLETE" if result.get("fundingDataAvailable") else "PARTIAL",
            "spot": "NOT_APPLICABLE" if result.get("spotDataQuality") == "NOT_APPLICABLE" else (
                "COMPLETE" if result.get("spotDataAvailable") else "PARTIAL"
            ),
            "latestClosed15mBar": bar_quality,
            "marketStructure15m": shadow["marketStructureStatus"],
            "marketStructure1h": shadow["marketStructureStatus"],
        },
        "marketStructureConfigHash": market_structure_config_hash,
        "legacyMatchedAtTime": True,
    }


def enrich_timeline_result_from_point_in_time(
    result: Mapping,
    fetched_observation: Mapping,
    *,
    analysis_time_ms: int,
    market_structure_config_hash: str,
) -> dict[str, object]:
    """Combine durable scanner state with a complete point-in-time observation.

    Legacy timeline rows are the source of truth for the matched decision and
    temporal market-phase state, but they do not persist full OHLCV or the OI
    sample count.  The fetched observation supplies those missing market-data
    fields without replacing the original decision/phase payload.
    """
    timeline_observation = project_timeline_result_to_observation(
        result,
        analysis_time_ms=analysis_time_ms,
        market_structure_config_hash=market_structure_config_hash,
    )
    enriched = copy.deepcopy(dict(fetched_observation))
    feature_core = enriched.get("featureCore")
    if not isinstance(feature_core, Mapping):
        raise PostEntryCollectionIntegrityError(
            "Timeline enrichment point-in-time featureCore eksik."
        )
    expected_identity = {
        "symbol": result.get("symbol"),
        "analysisTimeMs": analysis_time_ms,
        "signalCandleOpenTime": result.get("signalCandleOpenTime"),
        "signalCandleCloseTime": result.get("signalCandleCloseTime"),
    }
    for field, expected in expected_identity.items():
        actual = feature_core.get(field)
        if expected is not None and actual != expected:
            raise PostEntryCollectionIntegrityError(
                f"Timeline enrichment identity uyuşmuyor: {field}={actual!r}/{expected!r}"
            )
    expected_price = result.get("analysisPrice")
    actual_price = feature_core.get("analysisPrice")
    if expected_price is not None and (
        isinstance(actual_price, bool)
        or not isinstance(actual_price, (int, float))
        or not math.isclose(
            float(actual_price), float(expected_price), rel_tol=0.0, abs_tol=1e-12
        )
    ):
        raise PostEntryCollectionIntegrityError(
            "Timeline enrichment analysisPrice timeline ile uyuşmuyor."
        )

    derived = copy.deepcopy(enriched.get("derived") or {})
    for key, value in (timeline_observation.get("derived") or {}).items():
        if value is not None:
            derived[key] = copy.deepcopy(value)
    enriched["derived"] = derived
    enriched["legacyMatchedAtTime"] = True
    enriched["timelineEnrichedByPointInTimeFetch"] = True
    enriched["qualityReasons"] = list(dict.fromkeys(
        list(enriched.get("qualityReasons") or [])
        + ["TIMELINE_STATE_ENRICHED_FROM_POINT_IN_TIME_FETCH"]
    ))
    return enriched


def validate_post_entry_feature_record(record: Mapping) -> None:
    required = {
        "schemaVersion", "engineVersion", "pathSnapshotId", "lifecycleId", "symbol",
        "sourceDirection", "entryTimeMs", "entryPrice", "analysisTimeMs",
        "minutesSinceEntry", "barsSinceEntry", "isEntrySnapshot", "observationSource",
        "latestClosed15mBar", "features", "thresholdMembership",
        "scannerEligibilityAtTime", "marketStructureSummary", "marketStructureRef",
        "dataQuality", "missingFeatures", "qualityReasons", "qualityByFamily",
    }
    if set(record) != required:
        raise ValueError(
            f"Post-entry feature record key contract bozuk: missing={sorted(required-set(record))}, "
            f"extra={sorted(set(record)-required)}"
        )
    version_pair = (record["schemaVersion"], record["engineVersion"])
    if version_pair not in {
        (POST_ENTRY_SCHEMA_VERSION, POST_ENTRY_ENGINE_VERSION),
        ("1.0", "1.0-shadow"),  # frozen pre-storage fixture projection only
    }:
        raise ValueError("Post-entry feature schema/engine version uyuşmuyor.")
    expected = build_path_snapshot_id(record["lifecycleId"], record["analysisTimeMs"])
    if record["pathSnapshotId"] != expected:
        raise ValueError("pathSnapshotId lifecycle/time ile uyuşmuyor.")
    if record["observationSource"] not in {
        OBSERVATION_TIMELINE_REUSE, OBSERVATION_POINT_IN_TIME_FETCH,
    }:
        raise ValueError("Geçersiz observationSource.")
    if record["dataQuality"] not in {"COMPLETE", "PARTIAL"}:
        raise ValueError("dataQuality COMPLETE/PARTIAL olmalıdır.")
    if not isinstance(record["features"], Mapping):
        raise TypeError("features mapping olmalıdır.")
    features = record["features"]
    legacy_core = features.get("featureCoreVersion") == "1.0-shadow"
    required_core_fields = (
        FEATURE_SNAPSHOT_FIELDS - FEATURE_SNAPSHOT_PRE_ENTRY_FIELDS
        if legacy_core else FEATURE_SNAPSHOT_FIELDS
    )
    missing_core_fields = required_core_fields - set(features)
    if missing_core_fields:
        raise ValueError(f"Persisted features Stage-2 core alanları eksik: {sorted(missing_core_fields)}")
    core = {
        field: copy.deepcopy(features.get(field)) for field in FEATURE_SNAPSHOT_FIELDS
    }
    if legacy_core:
        core["featureCoreVersion"] = FEATURE_SNAPSHOT_CORE_VERSION
    validate_feature_snapshot_core(core)
    target_aware = features.get("targetAwareStructure")
    if target_aware is not None:
        validate_target_aware_structure(
            target_aware,
            entry_price=record["entryPrice"],
            direction=record["sourceDirection"],
        )
    downside_target_aware = features.get("downsideTargetAwareStructure")
    if downside_target_aware is not None:
        validate_downside_target_aware_structure(
            downside_target_aware,
            entry_price=record["entryPrice"],
            direction=record["sourceDirection"],
        )

    # Re-derive the Stage-1 identity contract at the durable artifact boundary.
    # Stage-4 schema 1.0 is fixed to the default 15m/240m plan.
    plan = build_lifecycle_plan(
        record["lifecycleId"], record["symbol"], record["sourceDirection"],
        record["entryTimeMs"], record["entryPrice"], DEFAULT_POST_ENTRY_CONFIG,
    )
    expected_identity = build_snapshot_identity(
        plan, record["analysisTimeMs"], DEFAULT_POST_ENTRY_CONFIG
    ).to_dict()
    for field in (
        "pathSnapshotId", "lifecycleId", "symbol", "sourceDirection",
        "entryTimeMs", "entryPrice", "analysisTimeMs", "minutesSinceEntry",
        "barsSinceEntry", "isEntrySnapshot",
    ):
        if record[field] != expected_identity[field]:
            raise ValueError(f"Persisted snapshot identity uyuşmuyor: {field}")

    bar = record["latestClosed15mBar"]
    if not isinstance(bar, Mapping):
        raise TypeError("latestClosed15mBar mapping olmalıdır.")
    expected_bar_keys = {
        "openTimeMs", "closeTimeMs", "open", "high", "low", "close",
        "volume", "quoteVolume",
    }
    if set(bar) != expected_bar_keys:
        raise ValueError("latestClosed15mBar key contract bozuk.")
    open_time = bar.get("openTimeMs")
    close_time = bar.get("closeTimeMs")
    for name, value in (("openTimeMs", open_time), ("closeTimeMs", close_time)):
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
            raise TypeError(f"latestClosed15mBar.{name} non-negative int/None olmalıdır.")
    if open_time is not None and close_time is not None and close_time < open_time:
        raise ValueError("latestClosed15mBar close open'dan önce olamaz.")
    if close_time is not None and close_time >= record["analysisTimeMs"]:
        raise ValueError("latestClosed15mBar future candle içeremez.")
    for name in ("open", "high", "low", "close", "volume", "quoteVolume"):
        value = bar.get(name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"latestClosed15mBar.{name} numeric/None olmalıdır.")
        if not math.isfinite(float(value)):
            raise ValueError(f"latestClosed15mBar.{name} finite olmalıdır.")
        if name in {"open", "high", "low", "close"} and float(value) <= 0:
            raise ValueError(f"latestClosed15mBar.{name} pozitif olmalıdır.")
        if name in {"volume", "quoteVolume"} and float(value) < 0:
            raise ValueError(f"latestClosed15mBar.{name} negatif olamaz.")
    open_price, high, low, close = (bar.get(name) for name in ("open", "high", "low", "close"))
    if high is not None and low is not None and high < low:
        raise ValueError("latestClosed15mBar high low'dan küçük olamaz.")
    if high is not None and open_price is not None and high < open_price:
        raise ValueError("latestClosed15mBar high open'dan küçük olamaz.")
    if high is not None and close is not None and high < close:
        raise ValueError("latestClosed15mBar high close'dan küçük olamaz.")
    if low is not None and open_price is not None and low > open_price:
        raise ValueError("latestClosed15mBar low open'dan büyük olamaz.")
    if low is not None and close is not None and low > close:
        raise ValueError("latestClosed15mBar low close'dan büyük olamaz.")

    # The compact latest bar and Stage-2 feature core describe the same closed
    # 15m candle.  They may both carry None for timeline-reuse fields that were
    # never persisted, but they must never disagree about a known value.
    bar_core_pairs = (
        ("openTimeMs", "signalCandleOpenTime"),
        ("closeTimeMs", "signalCandleCloseTime"),
        ("open", "latestOpen"),
        ("high", "latestHigh"),
        ("low", "latestLow"),
        ("close", "latestClose"),
    )
    for bar_field, core_field in bar_core_pairs:
        if bar.get(bar_field) != features.get(core_field):
            raise ValueError(
                f"latestClosed15mBar.{bar_field} features.{core_field} ile uyuşmuyor."
            )
    if bar.get("close") != features.get("analysisPrice"):
        raise ValueError("latestClosed15mBar.close features.analysisPrice ile uyuşmuyor.")
    if bar.get("close") != features.get("currentPrice"):
        raise ValueError("latestClosed15mBar.close features.currentPrice ile uyuşmuyor.")

    expected_membership = evaluate_snapshot_threshold_membership(
        features.get("priceChange1hPct")
    )
    if record.get("thresholdMembership") != expected_membership:
        raise ValueError(
            "thresholdMembership features.priceChange1hPct ile uyuşmuyor."
        )

    validate_snapshot_scanner_eligibility(record.get("scannerEligibilityAtTime"))
    validate_post_entry_market_structure_summary(record.get("marketStructureSummary"))
    ms_status = record["marketStructureSummary"].get("status")
    ms_ref = record.get("marketStructureRef")
    if ms_ref is not None and (not isinstance(ms_ref, str) or not ms_ref):
        raise TypeError("marketStructureRef non-empty str/None olmalıdır.")
    if ms_status in {"AVAILABLE", "PARTIAL"} and ms_ref is None:
        raise ValueError("AVAILABLE/PARTIAL MarketStructure raw ref taşımalıdır.")
    if record["dataQuality"] == "COMPLETE":
        if _latest_bar_missing_fields(bar):
            raise ValueError("COMPLETE feature row tam latestClosed15mBar gerektirir.")
        if record["features"].get("dataQuality") != "COMPLETE":
            raise ValueError("COMPLETE feature row COMPLETE FeatureSnapshotCore gerektirir.")
        if ms_status != "AVAILABLE":
            raise ValueError("COMPLETE feature row AVAILABLE MarketStructure gerektirir.")
    missing_features = record.get("missingFeatures")
    if not isinstance(missing_features, list) or any(not isinstance(x, str) or not x for x in missing_features):
        raise TypeError("Post-entry missingFeatures non-empty string list olmalıdır.")
    if len(set(missing_features)) != len(missing_features):
        raise ValueError("Post-entry missingFeatures duplicate içeremez.")
    if record["dataQuality"] == "PARTIAL" and not record.get("qualityReasons"):
        raise ValueError("PARTIAL feature row qualityReasons taşımalıdır.")
    if not isinstance(record.get("qualityByFamily"), Mapping):
        raise TypeError("qualityByFamily mapping olmalıdır.")
    forbidden = _find_forbidden_feature_record_paths(record)
    if forbidden:
        raise ValueError(f"Future/result field feature path'e sızdı: {forbidden}")
    json.dumps(dict(record), ensure_ascii=False, sort_keys=True, allow_nan=False)


_MARKET_STRUCTURE_TEMPORAL_KEYS = MARKET_STRUCTURE_TEMPORAL_KEYS

_MARKET_STRUCTURE_CAUSAL_FEATURE_KEYS = frozenset({
    "remainingPct", "remainingLower", "remainingUpper",
    "remainingDistancePct", "remainingDistanceAtr",
    "nearestBullishRemainingBelow", "nearestBearishRemainingAbove",
    "nearestBullishRemainingDistanceAtr", "nearestBearishRemainingDistanceAtr",
    # Resolved/current reaction excursion, not a post-entry outcome label.
    "excursionAtr", "excursionPct",
})

_TARGET_AWARE_CAUSAL_FVG_KEYS = frozenset({
    "remainingLower", "remainingUpper",
    "remainingDistancePct", "remainingDistanceAtr",
})


def _find_forbidden_feature_record_paths(record: Mapping) -> tuple[str, ...]:
    """Allow only explicitly enumerated causal MarketStructure state.

    ``remaining*`` is globally reserved for offline outcome labels.  The four
    target-aware FVG fields below are different: they describe the unfilled gap
    geometry already observable at ``analysisTimeMs``.  Keep that exception
    constrained to the validated target-aware FVG level path instead of
    weakening the global future-label guard.
    """
    forbidden = find_forbidden_future_paths(record)
    semantic_prefix = "$.marketStructureSummary.semantic."
    target_prefix = "$.features.targetAwareStructure.targets."
    downside_target_prefix = "$.features.downsideTargetAwareStructure.targets."
    return tuple(
        path for path in forbidden
        if not (
            (
                path.rsplit(".", 1)[-1] in _MARKET_STRUCTURE_CAUSAL_FEATURE_KEYS
                and path.startswith(semantic_prefix)
            )
            or (
                path.rsplit(".", 1)[-1] in _TARGET_AWARE_CAUSAL_FVG_KEYS
                and path.startswith(target_prefix)
                and (
                    ".bearishFvg.levels[" in path
                    or ".bearishLiquidityVoid.levels[" in path
                )
            )
            or (
                path.rsplit(".", 1)[-1] in _TARGET_AWARE_CAUSAL_FVG_KEYS
                and path.startswith(downside_target_prefix)
                and ".bullishFvg.levels[" in path
            )
        )
    )


def _find_forbidden_market_structure_paths(record: Mapping) -> tuple[str, ...]:
    """Keep future-label guards strict while allowing causal unfilled-gap state."""
    forbidden = find_forbidden_future_paths(record)
    allowed_prefixes = (
        "$.data.timeframes.",
        "$.data.marketStructure.timeframes.",
        "$.data.summary.semantic.",
    )
    return tuple(
        path for path in forbidden
        if not (
            path.rsplit(".", 1)[-1] in _MARKET_STRUCTURE_CAUSAL_FEATURE_KEYS
            and path.startswith(allowed_prefixes)
        )
    )


def _validate_market_structure_temporal_fields(value, analysis_time_ms: int, path: str = "$.data") -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            child = f"{path}.{key}"
            if is_market_structure_temporal_key(key) and item is not None:
                if isinstance(item, bool) or not isinstance(item, int) or item < 0:
                    raise TypeError(f"{child} non-negative int/None olmalıdır.")
                if item > analysis_time_ms:
                    raise ValueError(f"{child} analysisTimeMs sonrasını içeremez.")
            _validate_market_structure_temporal_fields(item, analysis_time_ms, child)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _validate_market_structure_temporal_fields(item, analysis_time_ms, f"{path}[{index}]")



def _ms_optional_time(value: Mapping, key: str, path: str):
    item = value.get(key)
    if item is None:
        return None
    if isinstance(item, bool) or not isinstance(item, int) or item < 0:
        raise TypeError(f"{path}.{key} non-negative int/None olmalıdır.")
    return item


def _validate_market_structure_event_ordering(value, path: str = "$.data") -> None:
    if isinstance(value, Mapping):
        keys = set(value)

        if {"pivot_time_ms", "confirmed_at_ms"} & keys:
            pivot = _ms_optional_time(value, "pivot_time_ms", path)
            confirmed = _ms_optional_time(value, "confirmed_at_ms", path)
            if pivot is not None and confirmed is not None and pivot > confirmed:
                raise ValueError(f"{path} pivot_time_ms confirmed_at_ms sonrasında olamaz.")

        if {"firstConfirmedAtMs", "lastUpdatedAtMs"} & keys:
            first = _ms_optional_time(value, "firstConfirmedAtMs", path)
            last = _ms_optional_time(value, "lastUpdatedAtMs", path)
            if first is not None and last is not None and first > last:
                raise ValueError(f"{path} firstConfirmedAtMs lastUpdatedAtMs sonrasında olamaz.")
            if first is not None:
                for event_key in ("lastTouchTimeMs", "lastBreakTimeMs", "lastReclaimTimeMs"):
                    event = _ms_optional_time(value, event_key, path)
                    if event is not None and event < first:
                        raise ValueError(f"{path}.{event_key} zone confirmation öncesinde olamaz.")
            if first is not None:
                for event_key in (
                    "directionalStateSinceMs", "firstSeenAtMs", "lastInteractionAtMs",
                    "lastRoleFlipTimeMs", "lastDirectionalValidationAtMs",
                    "validatedAtMs",
                ):
                    event = _ms_optional_time(value, event_key, path)
                    if event is not None and event < first:
                        raise ValueError(f"{path}.{event_key} zone confirmation öncesinde olamaz.")

        source_open = _ms_optional_time(value, "sourceBarOpenTimeMs", path)
        source_close = _ms_optional_time(value, "sourceBarCloseTimeMs", path)
        confirmed_at = _ms_optional_time(value, "confirmedAtMs", path)
        observed_at = _ms_optional_time(value, "observedAtMs", path)
        if source_open is not None and source_close is not None and source_open > source_close:
            raise ValueError(f"{path} source bar open/close sırası bozuk.")
        for label, available in (("confirmedAtMs", confirmed_at), ("observedAtMs", observed_at)):
            if source_close is not None and available is not None and source_close > available:
                raise ValueError(f"{path}.{label} source bar kapanışından önce olamaz.")

        touch_open = _ms_optional_time(value, "touchSourceBarOpenTimeMs", path)
        touch_close = _ms_optional_time(value, "touchSourceBarCloseTimeMs", path)
        touch_at = _ms_optional_time(value, "touchAtMs", path)
        if touch_open is not None and touch_close is not None and touch_open > touch_close:
            raise ValueError(f"{path} touch source bar sırası bozuk.")
        if touch_close is not None and touch_at is not None and touch_close > touch_at:
            raise ValueError(f"{path}.touchAtMs source bar kapanışından önce olamaz.")

        resolution_open = _ms_optional_time(value, "resolutionSourceBarOpenTimeMs", path)
        resolution_close = _ms_optional_time(value, "resolutionSourceBarCloseTimeMs", path)
        resolved_at = _ms_optional_time(value, "resolvedAtMs", path)
        if resolution_open is not None and resolution_close is not None and resolution_open > resolution_close:
            raise ValueError(f"{path} resolution source bar sırası bozuk.")
        if resolution_close is not None and resolved_at is not None and resolution_close > resolved_at:
            raise ValueError(f"{path}.resolvedAtMs source bar kapanışından önce olamaz.")
        if touch_at is not None and resolved_at is not None and resolved_at < touch_at:
            raise ValueError(f"{path}.resolvedAtMs touchAtMs öncesinde olamaz.")

        for alias, canonical in (
            ("firstSeenAt", "firstSeenAtMs"),
            ("lastInteractionAt", "lastInteractionAtMs"),
            ("touchAt", "touchAtMs"),
            ("resolvedAt", "resolvedAtMs"),
            ("sourceBarOpenTime", "sourceBarOpenTimeMs"),
            ("sourceBarCloseTime", "sourceBarCloseTimeMs"),
            ("confirmedAt", "confirmedAtMs"),
        ):
            left = _ms_optional_time(value, alias, path)
            right = _ms_optional_time(value, canonical, path)
            if left is not None and right is not None and left != right:
                raise ValueError(f"{path}.{alias} {canonical} aliası ile uyuşmuyor.")

        fvg_keys = {
            "createdFromAOpenTimeMs", "createdFromBOpenTimeMs", "createdFromCOpenTimeMs",
            "availableAtMs", "firstMitigationTimeMs", "fullyMitigatedAtMs", "invalidatedAtMs",
            "firstTouchAtMs",
        }
        if fvg_keys & keys:
            a = _ms_optional_time(value, "createdFromAOpenTimeMs", path)
            b = _ms_optional_time(value, "createdFromBOpenTimeMs", path)
            c = _ms_optional_time(value, "createdFromCOpenTimeMs", path)
            available = _ms_optional_time(value, "availableAtMs", path)
            pairs = ((a, b, "A<=B"), (b, c, "B<=C"))
            for left, right, label in pairs:
                if left is not None and right is not None and left > right:
                    raise ValueError(f"{path} FVG source order bozuk ({label}).")
            if c is not None and available is not None and c >= available:
                raise ValueError(f"{path} FVG C candle availableAtMs öncesinde olmalıdır.")
            if available is not None:
                for event_key in (
                    "firstTouchAtMs", "firstMitigationTimeMs",
                    "fullyMitigatedAtMs", "invalidatedAtMs",
                ):
                    event = _ms_optional_time(value, event_key, path)
                    if event is not None and event < available:
                        raise ValueError(f"{path}.{event_key} FVG availableAtMs öncesinde olamaz.")
            first_mitigation = _ms_optional_time(value, "firstMitigationTimeMs", path)
            fully_mitigated = _ms_optional_time(value, "fullyMitigatedAtMs", path)
            if (
                first_mitigation is not None and fully_mitigated is not None
                and fully_mitigated < first_mitigation
            ):
                raise ValueError(f"{path} fullyMitigatedAtMs firstMitigationTimeMs öncesinde olamaz.")
            follow_through = _ms_optional_time(value, "followThroughAvailableAtMs", path)
            if available is not None and follow_through is not None and follow_through < available:
                raise ValueError(f"{path}.followThroughAvailableAtMs availableAtMs öncesinde olamaz.")

        for key, item in value.items():
            _validate_market_structure_event_ordering(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _validate_market_structure_event_ordering(item, f"{path}[{index}]")


def validate_market_structure_raw_record(record: Mapping) -> None:
    required = {
        "marketStructureRef", "symbol", "analysisTimeMs", "engineVersion",
        "schemaVersion", "configHash", "status", "qualityReasons", "error", "data",
    }
    if set(record) != required:
        raise ValueError("MarketStructure raw record key contract bozuk.")
    status = record.get("status")
    if status not in {"AVAILABLE", "PARTIAL", "UNAVAILABLE"}:
        raise ValueError("MarketStructure raw status AVAILABLE/PARTIAL/UNAVAILABLE olmalıdır.")
    reasons = record.get("qualityReasons")
    if not isinstance(reasons, list) or any(not isinstance(x, str) or not x for x in reasons):
        raise TypeError("MarketStructure raw qualityReasons string list olmalıdır.")
    if len(set(reasons)) != len(reasons):
        raise ValueError("MarketStructure raw qualityReasons duplicate içeremez.")
    error = record.get("error")
    if error is not None and not isinstance(error, str):
        raise TypeError("MarketStructure raw error str/None olmalıdır.")
    data = record.get("data")
    if not isinstance(data, Mapping):
        raise TypeError("MarketStructure raw data mapping olmalıdır.")
    compact = data.get("artifactProjection") in {
        POST_ENTRY_MARKET_STRUCTURE_PROJECTION,
        LEGACY_POST_ENTRY_MARKET_STRUCTURE_PROJECTION,
    }
    if data.get("analysisTimeMs") != record.get("analysisTimeMs"):
        raise ValueError("MarketStructure raw analysisTimeMs uyuşmuyor.")
    if compact:
        compact_keys = {
            "artifactProjection", "analysisTimeMs", "engineVersion", "schemaVersion",
            "configHash", "projectionVersion", "historyScope", "historyBars",
            "historyCoverageThroughMs", "decisionImpact", "summary", "transitionSets",
        }
        validation_compact_keys = compact_keys | {"validationEntities"}
        if frozenset(data) not in {frozenset(compact_keys), frozenset(validation_compact_keys)}:
            raise ValueError("Compact MarketStructure data key contract bozuk.")
        validation_entities = data.get("validationEntities")
        if validation_entities is not None:
            if not isinstance(validation_entities, Mapping) or set(validation_entities) != {"15m", "1h"}:
                raise ValueError("Compact MarketStructure validationEntities contract bozuk.")
            for timeframe, entities in validation_entities.items():
                expected_entity_keys = {
                    "fvgs", "sourceTerminalFvgCount", "retentionPolicy", "truncated",
                }
                if not isinstance(entities, Mapping) or set(entities) != expected_entity_keys:
                    raise ValueError(
                        f"Compact MarketStructure validationEntities.{timeframe} bozuk."
                    )
                for count_field in ("sourceTerminalFvgCount",):
                    count = entities.get(count_field)
                    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                        raise TypeError(
                            f"Compact MarketStructure validationEntities.{timeframe}.{count_field} geçersiz."
                        )
                if entities.get("retentionPolicy") != "LATEST_TERMINAL_FVG":
                    raise ValueError(
                        f"Compact MarketStructure validationEntities.{timeframe}.retentionPolicy geçersiz."
                    )
                if type(entities.get("truncated")) is not bool:
                    raise TypeError(
                        f"Compact MarketStructure validationEntities.{timeframe}.truncated bool olmalıdır."
                    )
                for family, id_key in (("fvgs", "fvgId"),):
                    rows = entities.get(family)
                    if not isinstance(rows, list) or any(not isinstance(row, Mapping) for row in rows):
                        raise TypeError(
                            f"Compact MarketStructure validationEntities.{timeframe}.{family} list olmalıdır."
                        )
                    identifiers = [row.get(id_key) for row in rows]
                    if any(not isinstance(item, str) or not item for item in identifiers):
                        raise TypeError(
                            f"Compact MarketStructure validationEntities.{timeframe}.{family} kimliği bozuk."
                        )
                    if len(set(identifiers)) != len(identifiers):
                        raise ValueError(
                            f"Compact MarketStructure validationEntities.{timeframe}.{family} duplicate içeriyor."
                        )
        validate_post_entry_market_structure_summary(data.get("summary"))
        history_bars = data.get("historyBars")
        if not isinstance(history_bars, Mapping) or set(history_bars) != {"15m", "1h"}:
            raise ValueError("Compact MarketStructure historyBars contract bozuk.")
        for timeframe, count in history_bars.items():
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise TypeError(f"Compact MarketStructure historyBars.{timeframe} geçersiz.")
        coverage = data.get("historyCoverageThroughMs")
        if coverage is not None and (
            isinstance(coverage, bool) or not isinstance(coverage, int) or coverage < 0
        ):
            raise TypeError("Compact MarketStructure historyCoverageThroughMs geçersiz.")
        if coverage is not None and coverage > record["analysisTimeMs"]:
            raise ValueError("Compact MarketStructure historyCoverageThroughMs analysisTimeMs sonrasında olamaz.")
        summary = data["summary"]
        if (
            summary.get("summaryVersion") in {
                MARKET_STRUCTURE_SUMMARY_VERSION,
                PREVIOUS_ACTIVE_TRANSITIONS_SUMMARY_VERSION,
                PREVIOUS_ACTIVE_NEAREST_SUMMARY_VERSION,
                PREVIOUS_LIQUIDITY_SUMMARY_VERSION,
            }
            and data.get("historyScope") == "FIXED_WARMUP_FULL_HISTORY"
            and coverage != record["analysisTimeMs"]
        ):
            raise ValueError(
                "Liquidity semantic snapshot historyCoverageThroughMs >= analysisTimeMs gerektirir."
            )
        if (
            summary.get("status") != record.get("status")
            or summary.get("qualityReasons") != record.get("qualityReasons")
            or summary.get("error") != record.get("error")
        ):
            raise ValueError("Compact MarketStructure summary/envelope provenance uyuşmuyor.")
        sets = data.get("transitionSets")
        if not isinstance(sets, Mapping) or set(sets) != {"15m", "1h"}:
            raise ValueError("Compact MarketStructure transitionSets contract bozuk.")
        set_fields = {
            "directionalSupportIds", "directionalResistanceIds", "relevantKeyLevelIds",
            "crossedUnconfirmedSupportIds", "crossedUnconfirmedResistanceIds",
            "actionableFvgIds", "actionableBullishFvgIds", "actionableBearishFvgIds",
            "liquidityVoidIds", "dormantImbalanceIds",
        }
        legacy_set_fields = set_fields - {
            "crossedUnconfirmedSupportIds", "crossedUnconfirmedResistanceIds",
        }
        active_set_fields = set_fields | {
            "activeSupportIds", "activeResistanceIds",
        }
        summary_version = (data.get("summary") or {}).get("summaryVersion")
        if summary_version == "2.0-semantic":
            expected_set_fields = legacy_set_fields
        elif summary_version in {
            MARKET_STRUCTURE_SUMMARY_VERSION,
            PREVIOUS_ACTIVE_TRANSITIONS_SUMMARY_VERSION,
        }:
            expected_set_fields = active_set_fields
        else:
            expected_set_fields = set_fields
        for timeframe in ("15m", "1h"):
            item = sets.get(timeframe)
            if not isinstance(item, Mapping) or set(item) != expected_set_fields:
                raise ValueError(f"Compact MarketStructure transitionSets.{timeframe} bozuk.")
            for field, identifiers in item.items():
                if (
                    not isinstance(identifiers, list)
                    or any(not isinstance(value, str) or not value for value in identifiers)
                    or identifiers != sorted(set(identifiers))
                ):
                    raise ValueError(f"Compact MarketStructure {timeframe}.{field} ID listesi bozuk.")
            semantic = summary.get("semantic")
            timeframe_summary = (
                semantic.get(timeframe)
                if isinstance(semantic, Mapping) else None
            )
            if not isinstance(timeframe_summary, Mapping):
                continue

            def bind_count(count_field: str, id_field: str, source: Mapping) -> None:
                if id_field not in item:
                    return
                count = source.get(count_field)
                if count is not None and count != len(item[id_field]):
                    raise ValueError(
                        f"Compact MarketStructure {timeframe}.{count_field}/{id_field} uyuşmuyor."
                    )

            def bind_selector(
                source: Mapping, selector_field: str, id_field: str, id_key: str,
            ) -> None:
                if id_field not in item:
                    return
                selector = source.get(selector_field)
                if (
                    isinstance(selector, Mapping)
                    and selector.get(id_key) not in item[id_field]
                ):
                    raise ValueError(
                        f"Compact MarketStructure {timeframe}.{selector_field} {id_field} içinde değil."
                    )

            for count_field, id_field in (
                ("directionalSupportCount", "directionalSupportIds"),
                ("directionalResistanceCount", "directionalResistanceIds"),
                ("relevantKeyLevelCount", "relevantKeyLevelIds"),
                ("crossedUnconfirmedSupportCount", "crossedUnconfirmedSupportIds"),
                ("crossedUnconfirmedResistanceCount", "crossedUnconfirmedResistanceIds"),
                ("activeSupportCount", "activeSupportIds"),
                ("activeResistanceCount", "activeResistanceIds"),
            ):
                bind_count(count_field, id_field, timeframe_summary)
            for selector_field, id_field in (
                ("nearestDirectionalSupport", "directionalSupportIds"),
                ("nearestDirectionalResistance", "directionalResistanceIds"),
                ("nearestActiveSupport", "activeSupportIds"),
                ("nearestActiveResistance", "activeResistanceIds"),
            ):
                bind_selector(timeframe_summary, selector_field, id_field, "zoneId")

            imbalance = timeframe_summary.get("imbalance")
            if isinstance(imbalance, Mapping):
                for count_field, id_field in (
                    ("actionableBullishCount", "actionableBullishFvgIds"),
                    ("actionableBearishCount", "actionableBearishFvgIds"),
                    ("liquidityVoidCount", "liquidityVoidIds"),
                    ("dormantImbalanceCount", "dormantImbalanceIds"),
                ):
                    bind_count(count_field, id_field, imbalance)
                bind_selector(
                    imbalance, "nearestBullishFvg", "actionableBullishFvgIds",
                    "imbalanceId",
                )
                bind_selector(
                    imbalance, "nearestBearishFvg", "actionableBearishFvgIds",
                    "imbalanceId",
                )
            if set(item["actionableFvgIds"]) != (
                set(item["actionableBullishFvgIds"])
                | set(item["actionableBearishFvgIds"])
            ):
                raise ValueError(
                    f"Compact MarketStructure {timeframe}.actionableFvgIds yön kümeleriyle uyuşmuyor."
                )
            if set(item["actionableFvgIds"]) & set(item["liquidityVoidIds"]):
                raise ValueError(
                    f"Compact MarketStructure {timeframe} actionable/liquidity void kümeleri çakışıyor."
                )
            telemetry = (
                timeframe_summary.get("telemetry")
                if isinstance(timeframe_summary.get("telemetry"), Mapping) else {}
            )
            level_telemetry = telemetry.get("levels")
            if isinstance(level_telemetry, list) and level_telemetry:
                by_zone_id = {
                    value.get("zoneId"): value for value in level_telemetry
                    if isinstance(value, Mapping) and isinstance(value.get("zoneId"), str)
                }
                for id_field in ("directionalSupportIds", "directionalResistanceIds"):
                    for identifier in item[id_field]:
                        level = by_zone_id.get(identifier)
                        if level is not None and not (
                            level.get("directionalEligible") is True
                            and level.get("geometricEligible") is True
                        ):
                            raise ValueError(
                                f"Compact MarketStructure {timeframe}.{id_field} ineligible level içeriyor: {identifier}"
                            )
    _validate_market_structure_temporal_fields(data, record["analysisTimeMs"])
    _validate_market_structure_event_ordering(data)
    for field in ("engineVersion", "schemaVersion", "configHash"):
        if data.get(field) != record.get(field):
            raise ValueError(f"MarketStructure raw {field} envelope/data ile uyuşmuyor.")
    expected_ref = build_market_structure_ref(
        record["configHash"], record["symbol"], record["analysisTimeMs"],
        engine_version=record["engineVersion"],
        schema_version=(
            record["schemaVersion"]
            if compact and (data.get("summary") or {}).get("summaryVersion") in {
                MARKET_STRUCTURE_SUMMARY_VERSION,
                PREVIOUS_ACTIVE_TRANSITIONS_SUMMARY_VERSION,
                PREVIOUS_ACTIVE_NEAREST_SUMMARY_VERSION,
                PREVIOUS_LIQUIDITY_SUMMARY_VERSION,
            }
            else None
        ),
        projection_version=data["projectionVersion"],
        history_scope=data["historyScope"],
    ) if compact else build_market_structure_ref(
        record["configHash"], record["symbol"], record["analysisTimeMs"]
    )
    if record["marketStructureRef"] != expected_ref:
        raise ValueError("MarketStructure raw ref config/symbol/time ile uyuşmuyor.")
    forbidden = _find_forbidden_market_structure_paths(record)
    if forbidden:
        raise ValueError(f"Future/result field MarketStructure artifact'e sızdı: {forbidden}")
    json.dumps(dict(record), ensure_ascii=False, sort_keys=True, allow_nan=False)



def _latest_bar_missing_fields(bar: Mapping) -> tuple[str, ...]:
    required = (
        "openTimeMs", "closeTimeMs", "open", "high", "low", "close",
        "volume", "quoteVolume",
    )
    return tuple(field for field in required if bar.get(field) is None)


def _normalized_row_quality(feature_core: Mapping, observation: Mapping, ms_summary: Mapping) -> tuple[str, list[str]]:
    reasons = list(observation.get("qualityReasons") or [])
    quality = observation.get("dataQuality")
    if quality not in {"COMPLETE", "PARTIAL"}:
        raise ValueError("Observation dataQuality COMPLETE/PARTIAL olmalıdır.")
    if feature_core.get("dataQuality") != "COMPLETE":
        quality = "PARTIAL"
        reasons.append("FEATURE_CORE_PARTIAL")
    bar = observation.get("latestClosed15mBar")
    if not isinstance(bar, Mapping):
        raise TypeError("latestClosed15mBar mapping olmalıdır.")
    missing_bar = _latest_bar_missing_fields(bar)
    if missing_bar:
        quality = "PARTIAL"
        reasons.append("LATEST_CLOSED_15M_BAR_PARTIAL")
    if ms_summary.get("status") != "AVAILABLE":
        quality = "PARTIAL"
        reasons.append("MARKET_STRUCTURE_NOT_AVAILABLE")
    reasons = list(dict.fromkeys(reasons))
    if quality == "PARTIAL" and not reasons:
        reasons.append("PARTIAL_OBSERVATION")
    return quality, reasons

class _PreparedGroupObservation:
    """Owned inputs and lazy projection variants for one synchronous group."""

    def __init__(self, obligation, observation, observation_source, thresholds, *, _owned=False, _variant_uses=None):
        self.origin = observation
        self.identity = (obligation.symbol, obligation.analysis_time_ms, observation_source)
        # Research/policy sidecars are not inputs of the Stage-4 row builders.
        # Detach the consumed shadow surface, without copying unused sidecars.
        inputs = dict(observation)
        shadow = observation.get("marketStructureShadow")
        if isinstance(shadow, Mapping):
            inputs["marketStructureShadow"] = {key: shadow.get(key) for key in (
                "marketStructure", "marketStructureStatus",
                "marketStructureQualityReasons", "marketStructureError",
            )}
        # Acquisition and timeline projection already detach their output.
        # The collector transfers that owned result; standalone callers copy.
        self.observation = inputs if _owned else copy.deepcopy(inputs)
        self.thresholds = copy.deepcopy(thresholds)
        validate_feature_snapshot_core(self.observation["featureCore"])
        # These aliases are wholly inside the owned snapshot. Each public row
        # receives a deep copy of the combined base, never these objects.
        self.features = dict(self.observation["featureCore"])
        derived = self.observation.get("derived") or {}
        for key in _DERIVED_RESEARCH_FIELDS:
            self.features[key] = derived.get(key)
        self.summaries = {}
        self.raw_records = {}
        self.variant_uses = _variant_uses or {}

    @property
    def shadow(self):
        return self.observation.get("marketStructureShadow") or {
            "marketStructure": None, "marketStructureStatus": "UNAVAILABLE",
            "marketStructureQualityReasons": ["MARKET_STRUCTURE_UNAVAILABLE"],
            "marketStructureError": None,
        }

    def summary(self, telemetry=False):
        if telemetry not in self.summaries:
            self.summaries[telemetry] = build_post_entry_market_structure_summary(
                self.shadow, include_telemetry=telemetry,
            )
        return self.summaries[telemetry]

    def raw(self, telemetry):
        if self.variant_uses.get(telemetry) == 1:
            if not isinstance(self.shadow, Mapping) or not isinstance(self.shadow.get("marketStructure"), Mapping):
                return None
            return _raw_record_from_summary(
                symbol=self.identity[0], analysis_time_ms=self.identity[1], shadow=self.shadow,
                config_hash=self.observation.get("marketStructureConfigHash") or self.thresholds["marketStructureConfigHash"],
                include_telemetry=telemetry, summary=copy.deepcopy(self.summary(telemetry)),
            )
        if telemetry not in self.raw_records:
            if not isinstance(self.shadow, Mapping) or not isinstance(self.shadow.get("marketStructure"), Mapping):
                self.raw_records[telemetry] = None
            else:
                self.raw_records[telemetry] = _raw_record_from_summary(
                    symbol=self.identity[0], analysis_time_ms=self.identity[1],
                    shadow=self.shadow,
                    config_hash=self.observation.get("marketStructureConfigHash") or self.thresholds["marketStructureConfigHash"],
                    include_telemetry=telemetry, summary=self.summary(telemetry),
                )
        return copy.deepcopy(self.raw_records[telemetry])


def _prepare_group_observation(obligations, observation, source, thresholds):
    if len(obligations) <= 1:
        return None
    return _PreparedGroupObservation(
        obligations[0], observation, source, thresholds, _owned=True,
        _variant_uses={mode: sum(o.identity.is_entry_snapshot == mode for o in obligations) for mode in (False, True)},
    )


def _build_feature_row(obligation, observation, *, observation_source, thresholds, _prepared=None) -> tuple[dict, dict | None]:
    if _prepared is not None:
        if (
            _prepared.origin is not observation
            or _prepared.identity != (obligation.symbol, obligation.analysis_time_ms, observation_source)
            or _prepared.thresholds != thresholds
        ):
            raise PostEntryCollectionIntegrityError("Prepared observation group/context mismatch")
        observation = _prepared.observation
        thresholds = _prepared.thresholds
    feature_core = observation["featureCore"] if _prepared is not None else copy.deepcopy(observation["featureCore"])
    # Provider output is an artifact boundary: even injected/custom providers may
    # not bypass the Stage-2 core contract or its temporal/future-safety guards.
    if _prepared is None:
        validate_feature_snapshot_core(feature_core)
    if _prepared is not None:
        features = copy.deepcopy(_prepared.features)
    else:
        derived = copy.deepcopy(observation.get("derived") or {})
        features = dict(feature_core)
        # These are observation metadata, not candidate side effects.
        for key in _DERIVED_RESEARCH_FIELDS:
            features[key] = copy.deepcopy(derived.get(key))
    ms_shadow = observation.get("marketStructureShadow") or {
        "marketStructure": None, "marketStructureStatus": "UNAVAILABLE",
        "marketStructureQualityReasons": ["MARKET_STRUCTURE_UNAVAILABLE"],
        "marketStructureError": None,
    }
    target_aware = build_target_aware_structure(
        ms_shadow,
        entry_price=obligation.entry_price,
        direction=obligation.source_direction,
    )
    if target_aware is not None:
        features["targetAwareStructure"] = target_aware
    downside_target_aware = build_downside_target_aware_structure(
        ms_shadow,
        entry_price=obligation.entry_price,
        direction=obligation.source_direction,
    )
    if downside_target_aware is not None:
        features["downsideTargetAwareStructure"] = downside_target_aware
    ms_config_hash = observation.get("marketStructureConfigHash") or thresholds["marketStructureConfigHash"]
    if _prepared is not None:
        raw_ms = _prepared.raw(obligation.identity.is_entry_snapshot)
        ms_summary = copy.deepcopy(_prepared.summary())
    elif obligation.identity.is_entry_snapshot:
        raw_ms = build_market_structure_raw_record(
            symbol=obligation.symbol, analysis_time_ms=obligation.analysis_time_ms,
            shadow=ms_shadow, config_hash=ms_config_hash, include_telemetry=True,
        )
        ms_summary = build_post_entry_market_structure_summary(ms_shadow)
    else:
        ms_summary = build_post_entry_market_structure_summary(ms_shadow)
        raw_ms = None if not isinstance(ms_shadow.get("marketStructure"), Mapping) else _raw_record_from_summary(
            symbol=obligation.symbol, analysis_time_ms=obligation.analysis_time_ms,
            shadow=ms_shadow, config_hash=ms_config_hash, include_telemetry=False,
            summary=copy.deepcopy(ms_summary),
        )
    ms_ref = None if raw_ms is None else raw_ms["marketStructureRef"]
    # The feature row keeps the bounded summary. Full candidate telemetry is
    # stored once in the linked raw artifact for entry/signal snapshots.
    row_quality, row_quality_reasons = _normalized_row_quality(
        feature_core, observation, ms_summary
    )
    membership = evaluate_snapshot_threshold_membership(features.get("priceChange1hPct"))
    eligibility = evaluate_snapshot_scanner_eligibility(
        features,
        eligibility_version=thresholds["candidateEligibilityVersion"],
        min_price_change_1h_pct=thresholds["minPriceChange1hPct"],
        max_price_change_1h_pct=thresholds["maxPriceChange1hPct"],
        min_atr_pct_1h=thresholds["minAtrPct1h"],
        min_relative_volume_15m=thresholds["minRelativeVolume15m"],
        min_normalized_move_atr=thresholds["minNormalizedMoveAtr"],
        oi_min_samples=thresholds["oiMinSamples"],
        oi_window_min_minutes=thresholds["oiWindowMinMinutes"],
        oi_window_max_minutes=thresholds["oiWindowMaxMinutes"],
    )
    if observation_source == OBSERVATION_TIMELINE_REUSE and observation.get("legacyMatchedAtTime") is True:
        eligibility = {
            "candidateEligibilityVersion": thresholds["candidateEligibilityVersion"],
            "passesPriceGate": True, "passesAtrPctGate": True,
            "passesRvolGate": True,
            "passesNormalizedMoveGate": True, "oiWindowUsable": True,
            "passesCommonFilters": True, "rejectionReasons": [],
            "eligibilityProvenance": "LEGACY_MATCHED_RESULT",
        }
    else:
        eligibility["eligibilityProvenance"] = "RECOMPUTED_FROM_FEATURE_CORE"
    top_level_missing = list(dict.fromkeys(
        list(feature_core.get("missingFeatures") or [])
        + list(observation.get("missingFeatures") or [])
        + [f"latestClosed15mBar.{field}" for field in _latest_bar_missing_fields(observation["latestClosed15mBar"])]
    ))
    row = {
        **obligation.to_dict(),
        "schemaVersion": POST_ENTRY_SCHEMA_VERSION,
        "engineVersion": POST_ENTRY_ENGINE_VERSION,
        "observationSource": observation_source,
        "latestClosed15mBar": copy.deepcopy(observation["latestClosed15mBar"]),
        "features": features,
        "thresholdMembership": membership,
        "scannerEligibilityAtTime": eligibility,
        "marketStructureSummary": ms_summary,
        "marketStructureRef": ms_ref,
        "dataQuality": row_quality,
        "missingFeatures": top_level_missing,
        "qualityReasons": row_quality_reasons,
        "qualityByFamily": copy.deepcopy(observation.get("qualityByFamily") or {}),
    }
    validate_post_entry_feature_record(row)
    return row, raw_ms


def _verify_feature_market_structure_reference(feature_row, ms_store) -> None:
    ref = feature_row.get("marketStructureRef")
    if ref is None:
        return
    raw_record = ms_store.get(ref)
    if raw_record is None:
        raise PostEntryCollectionIntegrityError(
            f"Feature artifact MarketStructure ref'i eksik: {ref}"
        )
    expected_summary = market_structure_summary_from_raw_record(raw_record)
    if feature_row.get("marketStructureSummary") != expected_summary:
        raise PostEntryCollectionIntegrityError(
            f"Feature MarketStructure summary raw ref ile uyuşmuyor: {ref}"
        )


def _verify_feature_obligation_identity(feature_row: Mapping, obligation) -> None:
    expected = obligation.to_dict()
    for key, expected_value in expected.items():
        if feature_row.get(key) != expected_value:
            raise ArtifactIdentityConflict(
                "Existing feature row obligation identity ile uyuşmuyor: "
                f"{obligation.path_snapshot_id}.{key}"
            )


def _verify_completed_state_has_artifacts(repository, feature_store, ms_store) -> None:
    for tracker in repository.all():
        for analysis_time in tracker.completed_snapshot_times_ms:
            path_id = build_path_snapshot_id(tracker.lifecycle_id, analysis_time)
            row = feature_store.get(path_id)
            if row is None:
                raise PostEntryCollectionIntegrityError(
                    f"Tracker completed fakat feature artifact eksik: {path_id}"
                )
            _verify_feature_market_structure_reference(row, ms_store)
    for path_id in feature_store.keys():
        row = feature_store.get(path_id)
        if row is None:
            continue
        try:
            tracker = repository.get(row["lifecycleId"])
        except Exception as error:
            raise PostEntryCollectionIntegrityError(
                f"Feature artifact bilinmeyen lifecycle içeriyor: {path_id}"
            ) from error
        try:
            expected_identity = build_snapshot_identity(
                tracker.plan, int(row["analysisTimeMs"]), repository.config
            )
        except (TypeError, ValueError) as error:
            raise PostEntryCollectionIntegrityError(
                f"Feature artifact tracker schedule dışında: {path_id}"
            ) from error
        _verify_feature_obligation_identity(row, expected_identity)
        if (
            tracker.status == TRACKER_INCOMPLETE
            and int(row["analysisTimeMs"]) not in tracker.completed_snapshot_times_ms
        ):
            raise PostEntryCollectionIntegrityError(
                f"INCOMPLETE tracker ACK'siz feature artifact içeriyor: {path_id}"
            )


def fetch_post_entry_group(
    work_item: PostEntryGroupWorkItem,
    *,
    provider: PostEntryMarketDataProvider,
    thresholds: Mapping[str, object],
    enrich_timeline_reuse: bool = False,
    cancellation_token: PostEntryCancellationToken | None = None,
) -> PostEntryFetchResult:
    """Fetch one symbol/time observation without touching durable state."""
    if not isinstance(work_item, PostEntryGroupWorkItem):
        raise TypeError("work_item PostEntryGroupWorkItem olmalıdır.")
    cancellation_token = cancellation_token or PostEntryCancellationToken()
    cancellation_token.raise_if_cancelled()
    if not work_item.remaining_obligations:
        return PostEntryFetchResult(work_item, None, None)
    try:
        if work_item.timeline_result is not None:
            target_entry_mismatch = False
            for target_field in (
                "targetAwareStructure", "downsideTargetAwareStructure",
            ):
                timeline_target = work_item.timeline_result.get(target_field)
                if not isinstance(timeline_target, Mapping):
                    continue
                timeline_entry = timeline_target.get("entryPrice")
                if (
                    isinstance(timeline_entry, bool)
                    or not isinstance(timeline_entry, (int, float))
                    or not math.isfinite(float(timeline_entry))
                    or float(timeline_entry) <= 0
                ):
                    raise PostEntryCollectionIntegrityError(
                        f"Timeline {target_field} entryPrice geçersiz."
                    )
                target_entry_mismatch = target_entry_mismatch or any(
                    not math.isclose(
                        float(timeline_entry),
                        float(obligation.entry_price),
                        rel_tol=0.0,
                        abs_tol=1e-12,
                    )
                    for obligation in work_item.remaining_obligations
                )
            if enrich_timeline_reuse or target_entry_mismatch:
                fetched = acquire_post_entry_observation(
                    provider, work_item.symbol, work_item.analysis_time_ms
                )
                observation = enrich_timeline_result_from_point_in_time(
                    work_item.timeline_result,
                    fetched,
                    analysis_time_ms=work_item.analysis_time_ms,
                    market_structure_config_hash=thresholds["marketStructureConfigHash"],
                )
                if target_entry_mismatch:
                    observation.setdefault("qualityReasons", []).append(
                        "TIMELINE_TARGET_ENTRY_RECOMPUTED_FROM_POINT_IN_TIME"
                    )
            else:
                observation = project_timeline_result_to_observation(
                    work_item.timeline_result,
                    analysis_time_ms=work_item.analysis_time_ms,
                    market_structure_config_hash=thresholds["marketStructureConfigHash"],
                )
            source = OBSERVATION_TIMELINE_REUSE
        else:
            observation = acquire_post_entry_observation(
                provider, work_item.symbol, work_item.analysis_time_ms
            )
            source = OBSERVATION_POINT_IN_TIME_FETCH
        cancellation_token.raise_if_cancelled()
    except PostEntryCollectionIrrecoverableError as error:
        cancellation_token.raise_if_cancelled()
        return PostEntryFetchResult(
            work_item, None, None, irrecoverable_error=error
        )
    except PostEntryCollectionCancelledError:
        raise
    except BaseException as error:
        cancellation_token.cancel(error)
        raise
    observation = copy.deepcopy(observation)
    observation["observationSource"] = source
    return PostEntryFetchResult(work_item, observation, source)


def _scheduler_event(observer, event: str, *, ready, active, workers, limit) -> None:
    if observer is None:
        return
    observer({
        "event": event,
        "readyBufferSize": len(ready),
        "activeFetchCount": len(active),
        "configuredWorkers": workers,
        "readyBufferLimit": limit,
    })


def _iter_post_entry_fetch_results(
    work_items: tuple[PostEntryGroupWorkItem, ...],
    *,
    provider: PostEntryMarketDataProvider,
    thresholds: Mapping[str, object],
    max_workers: int,
    enrich_timeline_reuse: bool = False,
    scheduler_observer: Callable[[Mapping[str, int | str]], None] | None = None,
    cancellation_token: PostEntryCancellationToken | None = None,
):
    cancellation_token = cancellation_token or PostEntryCancellationToken()
    if max_workers == 1:
        for work_item in work_items:
            yield fetch_post_entry_group(
                work_item, provider=provider, thresholds=thresholds,
                enrich_timeline_reuse=enrich_timeline_reuse,
                cancellation_token=cancellation_token,
            )
        return

    ready_limit = 2 * max_workers
    by_symbol: dict[str, deque[PostEntryGroupWorkItem]] = defaultdict(deque)
    for work_item in work_items:
        by_symbol[work_item.symbol].append(work_item)
    eligible: list[tuple[int, str]] = [
        (queue[0].sequence_index, symbol)
        for symbol, queue in by_symbol.items()
    ]
    heapq.heapify(eligible)
    active: dict[Future, PostEntryGroupWorkItem] = {}
    active_symbols: set[str] = set()
    ready: dict[int, PostEntryFetchResult] = {}
    next_sequence = 0
    executor = ThreadPoolExecutor(
        max_workers=max_workers, thread_name_prefix="post-entry-fetch"
    )
    completed_normally = False
    try:
        while next_sequence < len(work_items):
            while (
                eligible
                and len(active) < max_workers
                and len(active) + len(ready) < ready_limit
            ):
                _, symbol = heapq.heappop(eligible)
                if symbol in active_symbols:
                    raise RuntimeError(f"Aynı sembol iki kez aktif schedule edildi: {symbol}")
                work_item = by_symbol[symbol].popleft()
                future = executor.submit(
                    fetch_post_entry_group,
                    work_item,
                    provider=provider,
                    thresholds=thresholds,
                    enrich_timeline_reuse=enrich_timeline_reuse,
                    cancellation_token=cancellation_token,
                )
                active[future] = work_item
                active_symbols.add(symbol)
                _scheduler_event(
                    scheduler_observer, "SUBMITTED", ready=ready,
                    active=active, workers=max_workers, limit=ready_limit,
                )

            if next_sequence in ready:
                result = ready.pop(next_sequence)
                next_sequence += 1
                _scheduler_event(
                    scheduler_observer, "COMMIT_READY", ready=ready,
                    active=active, workers=max_workers, limit=ready_limit,
                )
                yield result
                continue

            if not active:
                raise RuntimeError(
                    "Post-entry scheduler ilerleyemedi; sıradaki sequence hazır değil."
                )

            done, _ = wait(tuple(active), return_when=FIRST_COMPLETED)
            for future in sorted(
                done, key=lambda item: active[item].sequence_index
            ):
                work_item = active.pop(future)
                active_symbols.remove(work_item.symbol)
                try:
                    result = future.result()
                except BaseException as error:
                    cancellation_token.cancel(error)
                    for pending in active:
                        pending.cancel()
                    cause = cancellation_token.cause
                    if (
                        isinstance(error, PostEntryCollectionCancelledError)
                        and cause is not None
                        and cause is not error
                    ):
                        raise cause
                    raise
                ready[work_item.sequence_index] = result
                if by_symbol[work_item.symbol]:
                    next_item = by_symbol[work_item.symbol][0]
                    heapq.heappush(
                        eligible, (next_item.sequence_index, work_item.symbol)
                    )
                _scheduler_event(
                    scheduler_observer, "FETCH_COMPLETED", ready=ready,
                    active=active, workers=max_workers, limit=ready_limit,
                )
                if len(ready) > ready_limit:
                    raise RuntimeError("Post-entry ready buffer sınırı aşıldı.")
        completed_normally = True
    except BaseException as error:
        cancellation_token.cancel(error)
        raise
    finally:
        if not completed_normally:
            for future in active:
                future.cancel()
        executor.shutdown(
            # Request-scope globals and cache parity must not be finalized while
            # an in-flight worker can still mutate their state.
            wait=True,
            cancel_futures=not completed_normally,
        )


def _request_counts_snapshot(request_counts) -> dict[str, int]:
    value = request_counts() if callable(request_counts) else request_counts
    return dict(value or {})


def run_post_entry_collection_pass(
    *,
    repository: PostEntryTrackerRepository,
    state_store,
    timeline,
    provider: PostEntryMarketDataProvider,
    run_dir: str | Path,
    scan_end_ms: int,
    collection_as_of_ms: int,
    thresholds: Mapping[str, object],
    request_counts: Mapping[str, int] | Callable[[], Mapping[str, int]] | None = None,
    max_workers: int = 1,
    enrich_timeline_reuse: bool = False,
    scheduler_observer: Callable[[Mapping[str, int | str]], None] | None = None,
    cancellation_token: PostEntryCancellationToken | None = None,
    checkpoint_callback: Callable[[], object] | None = None,
) -> dict[str, object]:
    if (
        isinstance(max_workers, bool)
        or not isinstance(max_workers, int)
        or not 1 <= max_workers <= MAX_POST_ENTRY_WORKERS
    ):
        raise ValueError(
            f"max_workers 1 ile {MAX_POST_ENTRY_WORKERS} arasında olmalıdır."
        )
    if not repository.config.enabled:
        return {
            "trackerCount": 0, "writtenSnapshotCount": 0,
            "tailReplayRequired": False, "tailReplayUntilMs": None,
        }
    run_dir = Path(run_dir)
    assert_no_numbered_conflict_copies(run_dir)
    payload_store = None
    metadata_path = run_dir / "run_metadata.json"
    if metadata_path.exists():
        try:
            run_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise PostEntryCollectionIntegrityError(
                f"run_metadata.json okunamadı: {error}"
            ) from error
        storage_contract = (
            run_metadata.get("artifactStorage")
            if isinstance(run_metadata, Mapping) else None
        )
        if storage_contract is not None:
            validate_artifact_storage_contract(storage_contract)
            payload_store = ResearchPayloadStore(
                run_dir, create=False, defer_manifest_materialization=True
            )
        elif run_metadata.get("mode") == "BATCH_HISTORICAL":
            raise PostEntryCollectionIntegrityError(
                "BATCH_HISTORICAL Stage-4 collection referanslı artifactStorage "
                "gerektirir; legacy inline run desteklenmiyor."
            )
    feature_store = PostEntryFeatureArtifactStore(
        run_dir / FEATURE_PATH_FILENAME, validator=validate_post_entry_feature_record,
        payload_store=payload_store,
    )
    ms_store = PostEntryMarketStructureArtifactStore(
        run_dir / MARKET_STRUCTURE_RAW_FILENAME,
        validator=validate_market_structure_raw_record,
        payload_store=payload_store,
    )
    # A fully unavailable MarketStructure source legitimately produces zero raw
    # rows.  Downstream Stage-5 still hash-binds the empty source artifact.
    ms_store.ensure_exists()
    _verify_completed_state_has_artifacts(repository, feature_store, ms_store)
    timeline_index = build_timeline_result_index(timeline)
    tail_end = required_tail_replay_end_ms(repository, scan_end_ms)
    effective_as_of = min(
        collection_as_of_ms,
        tail_end if tail_end is not None else scan_end_ms,
    )
    obligations = get_due_snapshot_obligations(repository, effective_as_of)
    groups = group_due_obligations_by_symbol_and_time(obligations)
    existing_rows = [feature_store.get(key) for key in feature_store.keys()]
    existing_rows = [
        row for row in existing_rows
        if row is not None and int(row["analysisTimeMs"]) <= effective_as_of
    ]
    counted_group_keys = {
        (str(row["symbol"]), int(row["analysisTimeMs"]))
        for row in existing_rows
    }
    existing_group_keys = {
        (str(row["symbol"]), int(row["analysisTimeMs"]))
        for row in existing_rows
    }
    counters = {
        "timelineReuseCount": len({
            (str(row["symbol"]), int(row["analysisTimeMs"]))
            for row in existing_rows
            if row.get("observationSource") == OBSERVATION_TIMELINE_REUSE
        }),
        "pointInTimeFetchCount": len({
            (str(row["symbol"]), int(row["analysisTimeMs"]))
            for row in existing_rows
            if row.get("observationSource") == OBSERVATION_POINT_IN_TIME_FETCH
        }),
        # One observation is acquired per symbol/time group and shared by all
        # additional lifecycle obligations in that group.
        "observationCacheHitCount": max(
            0, len(existing_rows) - len(existing_group_keys)
        ),
    }
    if enrich_timeline_reuse:
        counters["timelineEnrichmentFetchCount"] = len({
            (str(row["symbol"]), int(row["analysisTimeMs"]))
            for row in existing_rows
            if (
                row.get("observationSource") == OBSERVATION_TIMELINE_REUSE
                and "TIMELINE_STATE_ENRICHED_FROM_POINT_IN_TIME_FETCH"
                in (row.get("qualityReasons") or [])
            )
        })
    obligation_ids = {item.path_snapshot_id for item in obligations}
    existing_ids = {str(row["pathSnapshotId"]) for row in existing_rows}
    total = len(obligation_ids | existing_ids)
    processed = len(existing_ids)

    def save_progress():
        progress = {
            "totalObligations": total,
            "completedObligations": processed,
            "remainingObligations": max(0, total - processed),
            "timelineReuse": counters["timelineReuseCount"],
            "pointInTimeFetch": counters["pointInTimeFetchCount"],
            "observationCacheHit": counters["observationCacheHitCount"],
            "requestCounts": _request_counts_snapshot(request_counts),
        }
        if enrich_timeline_reuse:
            progress["timelineEnrichmentFetch"] = counters[
                "timelineEnrichmentFetchCount"
            ]
        _atomic_write_json(run_dir / COLLECTION_PROGRESS_FILENAME, progress)
        if checkpoint_callback is not None:
            checkpoint_callback()

    save_progress()
    work_items = []
    for sequence_index, (symbol, analysis_time, group) in enumerate(groups):
        existing_rows = []
        remaining = []
        for obligation in group:
            existing = feature_store.get(obligation.path_snapshot_id)
            if existing is None:
                remaining.append(obligation)
            else:
                existing_rows.append((obligation, existing))
        work_items.append(PostEntryGroupWorkItem(
            sequence_index=sequence_index,
            symbol=symbol,
            analysis_time_ms=analysis_time,
            obligations=tuple(group),
            remaining_obligations=tuple(remaining),
            existing_rows=tuple(existing_rows),
            timeline_result=timeline_index.get((symbol, analysis_time)),
        ))

    for fetch_result in _iter_post_entry_fetch_results(
        tuple(work_items), provider=provider, thresholds=thresholds,
        max_workers=max_workers, scheduler_observer=scheduler_observer,
        enrich_timeline_reuse=enrich_timeline_reuse,
        cancellation_token=cancellation_token,
    ):
        # A sync provider can create a numbered sibling while HTTP work is in
        # flight. Detect it before mutating canonical tracker/artifact state.
        assert_no_numbered_conflict_copies(run_dir)
        if checkpoint_callback is not None:
            # Fetch may have consumed quota even if the following durable commit
            # is interrupted; checkpoint its completed request state first.
            checkpoint_callback()
        work_item = fetch_result.work_item
        symbol = work_item.symbol
        analysis_time = work_item.analysis_time_ms
        # Work items are precomputed. An earlier time point may have made one of
        # these lifecycle trackers terminal while this result was in flight.
        remaining = tuple(
            obligation for obligation in work_item.remaining_obligations
            if repository.get(obligation.lifecycle_id).status == TRACKER_ACTIVE
        )

        # Expected crash window: durable feature exists while tracker is still pending.
        for obligation, existing in work_item.existing_rows:
            if repository.get(obligation.lifecycle_id).status != TRACKER_ACTIVE:
                continue
            validate_post_entry_feature_record(existing)
            _verify_feature_market_structure_reference(existing, ms_store)
            _verify_feature_obligation_identity(existing, obligation)
            repository.acknowledge_snapshot(
                obligation.lifecycle_id, obligation.analysis_time_ms,
                path_snapshot_id=obligation.path_snapshot_id,
            )
            state_store.save(repository)

        if not remaining:
            save_progress()
            continue
        if fetch_result.irrecoverable_error is not None:
            for obligation in remaining:
                repository.mark_tracker_incomplete(
                    obligation.lifecycle_id,
                    f"IRRECOVERABLE_MISSING_HISTORY_AT_{analysis_time}:"
                    f"{fetch_result.irrecoverable_error}",
                )
            state_store.save(repository)
            save_progress()
            continue

        observation = fetch_result.observation
        source = fetch_result.observation_source
        if observation is None or source is None:
            raise PostEntryCollectionIntegrityError(
                f"Fetch sonucu observation/source eksik: {symbol}@{analysis_time}"
            )
        group_key = (symbol, analysis_time)
        counters["observationCacheHitCount"] += max(0, len(remaining) - 1)
        if group_key not in counted_group_keys:
            if source == OBSERVATION_TIMELINE_REUSE:
                counters["timelineReuseCount"] += 1
                if observation.get("timelineEnrichedByPointInTimeFetch") is True:
                    counters["timelineEnrichmentFetchCount"] = (
                        counters.get("timelineEnrichmentFetchCount", 0) + 1
                    )
            else:
                counters["pointInTimeFetchCount"] += 1
            counted_group_keys.add(group_key)

        # Raw MarketStructure is shared by all lifecycle obligations at symbol/time.
        prepared = _prepare_group_observation(remaining, observation, source, thresholds)
        first_row, raw_ms = _build_feature_row(
            remaining[0], observation, observation_source=source, thresholds=thresholds,
            _prepared=prepared,
        )
        if raw_ms is not None:
            ms_store.append_if_absent(raw_ms)
        rows = [(remaining[0], first_row)]
        for obligation in remaining[1:]:
            row, duplicate_raw = _build_feature_row(
                obligation, observation, observation_source=source, thresholds=thresholds,
                _prepared=prepared,
            )
            if duplicate_raw is not None:
                ms_store.append_if_absent(duplicate_raw)
            rows.append((obligation, row))

        # Transaction order: all group artifacts, merged manifest, then ACKs.
        # This keeps manifest fsync cost at one per symbol/time group while
        # retaining the same crash-safe boundary for every obligation.
        for obligation, row in rows:
            feature_store.append_if_absent(row)
        if payload_store is not None:
            # Feature rows now durably reference their blobs. Publish the
            # inventory before any ACK so crash recovery can trust both.
            payload_store.checkpoint_manifest()
        for obligation, row in rows:
            repository.acknowledge_snapshot(
                obligation.lifecycle_id, obligation.analysis_time_ms,
                path_snapshot_id=obligation.path_snapshot_id,
            )
            state_store.save(repository)
            processed += 1
            save_progress()

        del prepared

    # A tracker may have become terminal after a pre-existing crash-window row
    # was discovered. Reconcile again before publishing completion artifacts.
    _verify_completed_state_has_artifacts(repository, feature_store, ms_store)
    assert_no_numbered_conflict_copies(run_dir)
    summary = build_collection_summary(
        repository, feature_store, ms_store,
        counters=counters, request_counts=_request_counts_snapshot(request_counts),
        scan_end_ms=scan_end_ms, tail_replay_until_ms=tail_end,
    )
    if payload_store is not None:
        payload_store.checkpoint_manifest()
        payload_store.materialize_manifest()
    _atomic_write_json(run_dir / COLLECTION_SUMMARY_FILENAME, summary)
    save_progress()
    assert_no_numbered_conflict_copies(run_dir)
    return summary
