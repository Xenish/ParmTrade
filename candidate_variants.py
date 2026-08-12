"""Shadow candidate-variant engine for Stage 1 movement-threshold research.

The engine deliberately has no network dependencies.  It consumes already
matched historical snapshots, evaluates active minimum absolute 1h-move
thresholds, and rebuilds independent lifecycle histories by calling the
scanner's existing lifecycle step function through dependency injection.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Mapping, MutableMapping

CANDIDATE_VARIANT_ENGINE_VERSION = "1.1"
BASELINE_VARIANT_ID = "PRICE_1H_MIN_1_5"
CANDIDATE_VARIANTS = {
    BASELINE_VARIANT_ID: {
        "minPriceChange1hPct": 1.5,
        "role": "BASELINE",
    },
    "PRICE_1H_MIN_2_0": {
        "minPriceChange1hPct": 2.0,
        "role": "SHADOW",
    },
}
LEGACY_CANDIDATE_VARIANTS = {
    "PRICE_1H_MIN_1_0": {
        "minPriceChange1hPct": 1.0,
        "role": "LEGACY_RESEARCH_BASELINE",
    },
}
SUPPORTED_CANDIDATE_VARIANTS = {
    **LEGACY_CANDIDATE_VARIANTS,
    **CANDIDATE_VARIANTS,
}

VARIANT_REJECTION_PRICE_BELOW_MIN = "PRICE_CHANGE_BELOW_VARIANT_MIN"
VARIANT_REJECTION_PRICE_UNAVAILABLE = "PRICE_CHANGE_UNAVAILABLE"
VARIANT_EVALUATION_COMPLETE = "COMPLETE"
VARIANT_EVALUATION_UNCERTAIN = "UNCERTAIN"

_VARIANT_INITIAL_SNAPSHOT_FIELDS = (
    "priceChange1hPct",
    "priceChange24hPct",
    "quoteVolume24h",
    "atr14_1h",
    "atrPct1h",
    "normalizedMove1h",
    "ema20_1h",
    "ema50_1h",
    "emaDistanceAtr",
    "relativeVolume15m",
    "breakoutCandleRvol15m",
    "breakoutExtensionAtr",
    "openInterestChange1hPct",
    "takerBuyShare15mPct",
    "takerBuyShare1hPct",
    "cvdDeltaRatio1hPct",
    "fundingRatePct",
    "spotConfirmation",
    "spotRvol15m",
    "trend1h",
    "breakoutFreshness",
    "setupType",
    "positioningScenario",
    "opportunityType",
    "signalStatus",
    "score",
    "legacyScore",
    "scores",
    "scoreDetails",
    "dataQuality",
)


def _json_hash(value: Any) -> str:
    canonical = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def candidate_variant_config_hash() -> str:
    """Hash only mathematical variant settings, never operational workers."""
    return _json_hash({
        "engineVersion": CANDIDATE_VARIANT_ENGINE_VERSION,
        "variants": CANDIDATE_VARIANTS,
    })


def build_candidate_variant_manifest(common_filter_reference: str | None = None) -> dict:
    return {
        "candidateVariantEngineVersion": CANDIDATE_VARIANT_ENGINE_VERSION,
        "variants": [
            {
                "id": variant_id,
                "role": config["role"],
                "minPriceChange1hPct": config["minPriceChange1hPct"],
            }
            for variant_id, config in CANDIDATE_VARIANTS.items()
        ],
        "commonFilterReference": common_filter_reference,
        "variantConfigHash": candidate_variant_config_hash(),
        "decisionImpact": "SHADOW_ONLY",
        "variantEngineAdditionalHttpRequests": 0,
    }


def evaluate_candidate_variants(item: Mapping[str, Any]) -> dict:
    """Pure threshold eligibility evaluation for an already matched snapshot."""
    raw_value = item.get("priceChange1hPct")
    try:
        price_change = float(raw_value)
    except (TypeError, ValueError):
        price_change = None
    if price_change is not None and not math.isfinite(price_change):
        price_change = None

    data_quality = item.get("dataQuality")
    evaluation_status = (
        VARIANT_EVALUATION_UNCERTAIN
        if data_quality == "PARTIAL"
        else VARIANT_EVALUATION_COMPLETE
    )
    output = {}
    for variant_id, config in CANDIDATE_VARIANTS.items():
        minimum = float(config["minPriceChange1hPct"])
        if price_change is None:
            eligible = False
            rejection = VARIANT_REJECTION_PRICE_UNAVAILABLE
        else:
            eligible = price_change >= minimum
            rejection = None if eligible else VARIANT_REJECTION_PRICE_BELOW_MIN
        detail = {
            "eligible": eligible,
            "minPriceChange1hPct": minimum,
            "actualPriceChange1hPct": price_change,
            "evaluationStatus": evaluation_status,
        }
        if rejection is not None:
            detail["rejectionReason"] = rejection
        output[variant_id] = detail
    return output


def annotate_candidate_variant_eligibility(item: MutableMapping[str, Any]) -> dict:
    details = evaluate_candidate_variants(item)
    item["candidateVariantEligibility"] = {
        variant_id: bool(detail["eligible"])
        for variant_id, detail in details.items()
    }
    item["candidateVariantEvaluation"] = copy.deepcopy(details)
    item["candidateVariantEngineVersion"] = CANDIDATE_VARIANT_ENGINE_VERSION
    return details


def _augment_variant_record(
    record: MutableMapping[str, Any],
    item: Mapping[str, Any],
    variant_id: str,
    *,
    parent_baseline_id: str | None,
    baseline_record: Mapping[str, Any] | None,
) -> None:
    config = CANDIDATE_VARIANTS[variant_id]
    record["variantId"] = variant_id
    record["variantRole"] = config["role"]
    record["candidateVariantEngineVersion"] = CANDIDATE_VARIANT_ENGINE_VERSION
    record["minPriceChange1hPct"] = float(config["minPriceChange1hPct"])

    initial_snapshot = record.setdefault("initialSnapshot", {})
    for field in _VARIANT_INITIAL_SNAPSHOT_FIELDS:
        if field in item:
            initial_snapshot[field] = copy.deepcopy(item.get(field))
    initial_snapshot.update({
        "variantId": variant_id,
        "variantRole": config["role"],
        "candidateVariantEngineVersion": CANDIDATE_VARIANT_ENGINE_VERSION,
        "minPriceChange1hPct": float(config["minPriceChange1hPct"]),
    })

    if variant_id == BASELINE_VARIANT_ID:
        record["parentBaselineVariantLifecycleId"] = record["signalId"]
        record["entryDelayFromBaselineMinutes"] = 0
        record["baselineLineageStatus"] = "BASELINE"
        return

    record["parentBaselineVariantLifecycleId"] = parent_baseline_id
    if baseline_record is None or parent_baseline_id is None:
        record["entryDelayFromBaselineMinutes"] = None
        record["baselineLineageStatus"] = "UNRESOLVED"
        return
    delay_ms = int(record["signalTimeMs"]) - int(baseline_record["signalTimeMs"])
    delay_minutes = max(0, delay_ms // 60_000)
    record["entryDelayFromBaselineMinutes"] = int(delay_minutes)
    record["baselineLineageStatus"] = (
        "RETAINED_SAME_TIME" if delay_minutes == 0 else "RETAINED_DELAYED"
    )


def _record_by_id(history: Mapping[str, Any], signal_id: str | None):
    if signal_id is None:
        return None
    return next(
        (
            record
            for record in history.get("signals", [])
            if record.get("signalId") == signal_id
        ),
        None,
    )


def rebuild_candidate_variant_lifecycles(
    timeline: Iterable[MutableMapping[str, Any]],
    apply_lifecycle_step: Callable[..., list],
    *,
    continuity_grace_steps: int,
) -> dict:
    """Rebuild all variant histories deterministically from the legacy timeline."""
    states = {variant_id: {} for variant_id in CANDIDATE_VARIANTS}
    histories = {
        variant_id: {
            "candidateVariantEngineVersion": CANDIDATE_VARIANT_ENGINE_VERSION,
            "variantId": variant_id,
            "variantRole": CANDIDATE_VARIANTS[variant_id]["role"],
            "minPriceChange1hPct": CANDIDATE_VARIANTS[variant_id]["minPriceChange1hPct"],
            "signals": [],
        }
        for variant_id in CANDIDATE_VARIANTS
    }
    variant_timeline = []

    ordered_rows = sorted(timeline, key=lambda row: row["effectiveTimeUtc"])
    for row in ordered_rows:
        point_view = {
            "effectiveTimeUtc": row.get("effectiveTimeUtc"),
            "status": row.get("status"),
            "variants": {},
        }
        if row.get("status") != "COMPLETED":
            variant_timeline.append(point_view)
            continue

        raw_results = row.get("matchedResults", [])
        evaluations_by_symbol = {}
        for raw_item in raw_results:
            details = annotate_candidate_variant_eligibility(raw_item)
            evaluations_by_symbol[raw_item.get("symbol")] = details

        point = datetime.fromisoformat(row["effectiveTimeUtc"])
        raw_uncertain = set(row.get("uncertainSymbols", []))

        for variant_id, config in CANDIDATE_VARIANTS.items():
            state = states[variant_id]
            history = histories[variant_id]
            lifecycle_results = []
            variant_uncertain = set(raw_uncertain)
            partial_preserved_symbols = []
            threshold_eligible_symbols = []

            for raw_item in raw_results:
                symbol = raw_item["symbol"]
                detail = evaluations_by_symbol[symbol][variant_id]
                if detail["eligible"]:
                    threshold_eligible_symbols.append(symbol)

                if raw_item.get("dataQuality") == "PARTIAL":
                    variant_uncertain.add(symbol)
                    if symbol in state:
                        copied = copy.deepcopy(raw_item)
                        copied["variantId"] = variant_id
                        copied["candidateVariantEngineVersion"] = CANDIDATE_VARIANT_ENGINE_VERSION
                        lifecycle_results.append(copied)
                        partial_preserved_symbols.append(symbol)
                    continue

                if not detail["eligible"]:
                    continue
                copied = copy.deepcopy(raw_item)
                copied["variantId"] = variant_id
                copied["candidateVariantEngineVersion"] = CANDIDATE_VARIANT_ENGINE_VERSION
                lifecycle_results.append(copied)

            events = apply_lifecycle_step(
                state,
                history,
                lifecycle_results,
                point,
                variant_uncertain,
                continuity_grace_steps=continuity_grace_steps,
                model_metadata_ref=row.get("modelMetadataRef"),
                signal_id_prefix=variant_id,
            )

            baseline_state = states[BASELINE_VARIANT_ID]
            baseline_history = histories[BASELINE_VARIANT_ID]
            item_by_signal_id = {
                item.get("signalId"): item
                for item in lifecycle_results
                if item.get("signalId")
            }
            for event in events:
                if event.get("event") != "NEW":
                    continue
                signal_id = event.get("signalId")
                record = _record_by_id(history, signal_id)
                item = item_by_signal_id.get(signal_id)
                if record is None or item is None:
                    continue
                if variant_id == BASELINE_VARIANT_ID:
                    parent_id = signal_id
                    baseline_record = record
                else:
                    parent_id = (
                        baseline_state.get(item["symbol"], {}).get("signalId")
                    )
                    baseline_record = _record_by_id(
                        baseline_history, parent_id
                    )
                _augment_variant_record(
                    record,
                    item,
                    variant_id,
                    parent_baseline_id=parent_id,
                    baseline_record=baseline_record,
                )

            # Ensure migrated/rebuilt records keep explicit variant metadata even
            # when no NEW event occurred in this point.
            for record in history.get("signals", []):
                record.setdefault("variantId", variant_id)
                record.setdefault("variantRole", config["role"])
                record.setdefault(
                    "candidateVariantEngineVersion",
                    CANDIDATE_VARIANT_ENGINE_VERSION,
                )
                record.setdefault(
                    "minPriceChange1hPct",
                    float(config["minPriceChange1hPct"]),
                )

            event_counts = {
                name: sum(event.get("event") == name for event in events)
                for name in (
                    "NEW", "UPDATED", "UPGRADED", "DOWNGRADED",
                    "UNCHANGED", "EXPIRED",
                )
            }
            point_view["variants"][variant_id] = {
                "role": config["role"],
                "minPriceChange1hPct": float(config["minPriceChange1hPct"]),
                "thresholdEligibleSnapshotCount": len(threshold_eligible_symbols),
                "eligibleSnapshotCount": len(lifecycle_results),
                "partialPreservedCount": len(partial_preserved_symbols),
                "activeLifecycleCount": len(state),
                "symbols": sorted(item["symbol"] for item in lifecycle_results),
                "thresholdEligibleSymbols": sorted(threshold_eligible_symbols),
                "partialPreservedSymbols": sorted(partial_preserved_symbols),
                **{name.lower(): count for name, count in event_counts.items()},
            }

        variant_timeline.append(point_view)

    return {
        "states": states,
        "histories": histories,
        "timeline": variant_timeline,
        "manifest": build_candidate_variant_manifest(),
    }


def mark_active_at_range_end(result: MutableMapping[str, Any]) -> None:
    states = result.get("states", {})
    histories = result.get("histories", {})
    for variant_id, state in states.items():
        active_ids = {entry.get("signalId") for entry in state.values()}
        for record in histories.get(variant_id, {}).get("signals", []):
            if record.get("signalId") in active_ids:
                record["lifecycleStatus"] = "ACTIVE_AT_RANGE_END"


def candidate_variant_summary(result: Mapping[str, Any]) -> dict:
    output = {}
    variant_timeline = result.get("timeline", [])
    for variant_id, config in CANDIDATE_VARIANTS.items():
        history = result.get("histories", {}).get(variant_id, {"signals": []})
        records = history.get("signals", [])
        snapshot_hits = sum(
            int(row.get("variants", {}).get(variant_id, {}).get("eligibleSnapshotCount", 0))
            for row in variant_timeline
            if row.get("status") == "COMPLETED"
        )
        threshold_hits = sum(
            int(row.get("variants", {}).get(variant_id, {}).get("thresholdEligibleSnapshotCount", 0))
            for row in variant_timeline
            if row.get("status") == "COMPLETED"
        )
        output[variant_id] = {
            "role": config["role"],
            "minPriceChange1hPct": float(config["minPriceChange1hPct"]),
            "snapshotHitCount": snapshot_hits,
            "thresholdEligibleSnapshotCount": threshold_hits,
            "uniqueLifecycleCount": len(records),
            "completed4hLifecycleCount": sum(
                record.get("excursions", {}).get("4h", {}).get("status") == "EVALUATED"
                for record in records
            ),
            "completed4hOutcomeCount": sum(
                record.get("outcomes", {}).get("4h", {}).get("status") == "EVALUATED"
                for record in records
            ),
            "activeAtRangeEndCount": sum(
                record.get("lifecycleStatus") == "ACTIVE_AT_RANGE_END"
                for record in records
            ),
            "failedOutcomeSymbolCount": len({
                record.get("symbol")
                for record in records
                if record.get("historicalOutcomeDataUnavailable")
            }),
            "variantEngineAdditionalHttpRequests": 0,
        }
    return output


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _write_json_atomic(path: Path, value: Any) -> None:
    _write_text_atomic(
        path,
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
    )


def write_candidate_variant_artifacts(
    run_dir: Path | str,
    result: Mapping[str, Any],
    *,
    common_filter_reference: str | None = None,
) -> None:
    root = Path(run_dir) / "candidate_variants"
    root.mkdir(parents=True, exist_ok=True)
    manifest = build_candidate_variant_manifest(common_filter_reference)
    _write_json_atomic(root / "manifest.json", manifest)
    timeline_rows = sorted(
        result.get("timeline", []), key=lambda row: row.get("effectiveTimeUtc") or ""
    )
    _write_text_atomic(
        root / "timeline.jsonl",
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in timeline_rows),
    )
    summary = candidate_variant_summary(result)
    _write_json_atomic(root / "summary.json", summary)
    for variant_id in CANDIDATE_VARIANTS:
        variant_root = root / variant_id
        variant_root.mkdir(parents=True, exist_ok=True)
        history = copy.deepcopy(
            result.get("histories", {}).get(variant_id, {"signals": []})
        )
        _write_json_atomic(variant_root / "lifecycle_history.json", history)
        _write_json_atomic(variant_root / "summary.json", summary[variant_id])



def load_candidate_variant_artifacts(run_dir: Path | str) -> dict | None:
    """Load Stage-1 candidate artifacts from a completed source run.

    Absence is intentionally backward compatible: pre-Stage-1 runs simply
    return ``None`` and EVALUATION_ONLY keeps its legacy behavior.
    """
    root = Path(run_dir) / "candidate_variants"
    manifest_path = root / "manifest.json"
    if not manifest_path.exists():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"candidate variant manifest okunamadı: {error}") from error
    if not isinstance(manifest, dict):
        raise RuntimeError("candidate variant manifest object olmalıdır.")

    declared_ids = [
        item.get("id") for item in manifest.get("variants", [])
        if isinstance(item, dict) and item.get("id")
    ]
    variant_ids = declared_ids or list(CANDIDATE_VARIANTS)
    unknown = [
        variant_id for variant_id in variant_ids
        if variant_id not in SUPPORTED_CANDIDATE_VARIANTS
    ]
    if unknown:
        raise RuntimeError(
            "Desteklenmeyen candidate variant artifact: " + ", ".join(sorted(unknown))
        )

    histories = {}
    for variant_id in variant_ids:
        path = root / variant_id / "lifecycle_history.json"
        if not path.exists():
            raise RuntimeError(
                f"candidate variant lifecycle artifact eksik: {variant_id}"
            )
        try:
            history = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(
                f"candidate variant lifecycle artifact okunamadı ({variant_id}): {error}"
            ) from error
        if not isinstance(history, dict) or not isinstance(history.get("signals"), list):
            raise RuntimeError(
                f"candidate variant lifecycle artifact geçersiz: {variant_id}"
            )
        histories[variant_id] = history

    source_summary = None
    summary_path = root / "summary.json"
    if summary_path.exists():
        try:
            source_summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(f"candidate variant summary okunamadı: {error}") from error
        if not isinstance(source_summary, dict):
            raise RuntimeError("candidate variant summary object olmalıdır.")

    return {
        "root": root,
        "manifest": manifest,
        "histories": histories,
        "summary": source_summary or {},
    }


def candidate_variant_evaluation_summary(
    histories: Mapping[str, Mapping[str, Any]],
    *,
    source_summary: Mapping[str, Any] | None = None,
) -> dict:
    """Build additive EVALUATION_ONLY summary from evaluated variant records."""
    source_summary = source_summary or {}
    output = {}
    for variant_id in histories:
        config = SUPPORTED_CANDIDATE_VARIANTS[variant_id]
        records = histories[variant_id].get("signals", [])
        base = copy.deepcopy(source_summary.get(variant_id) or {})
        base.update({
            "role": config["role"],
            "minPriceChange1hPct": float(config["minPriceChange1hPct"]),
            "uniqueLifecycleCount": len(records),
            "completed4hLifecycleCount": sum(
                record.get("excursions", {}).get("4h", {}).get("status") == "EVALUATED"
                for record in records
            ),
            "completed4hOutcomeCount": sum(
                record.get("outcomes", {}).get("4h", {}).get("status") == "EVALUATED"
                for record in records
            ),
            "completedOutcomeTrackingCount": sum(
                record.get("outcomeTrackingStatus") == "COMPLETED"
                for record in records
            ),
            "pendingOutcomeTrackingCount": sum(
                record.get("outcomeTrackingStatus") == "PENDING"
                for record in records
            ),
            "failedOutcomeSymbolCount": len({
                record.get("symbol") for record in records
                if record.get("historicalOutcomeDataUnavailable")
            }),
            "evaluationOnly": True,
            "variantEngineAdditionalHttpRequests": 0,
        })
        output[variant_id] = base
    return output


def write_candidate_variant_evaluation_artifacts(
    run_dir: Path | str,
    source_bundle: Mapping[str, Any],
    evaluated_histories: Mapping[str, Mapping[str, Any]],
) -> dict:
    """Write EVALUATION_ONLY candidate artifacts without touching the source run."""
    root = Path(run_dir) / "candidate_variants"
    root.mkdir(parents=True, exist_ok=True)

    source_manifest = copy.deepcopy(source_bundle.get("manifest") or {})
    source_manifest.update({
        "artifactMode": "EVALUATION_ONLY",
        "sourceArtifactMode": "SCAN_ONLY",
    })
    _write_json_atomic(root / "manifest.json", source_manifest)

    summary = candidate_variant_evaluation_summary(
        evaluated_histories,
        source_summary=source_bundle.get("summary") or {},
    )
    _write_json_atomic(root / "summary.json", summary)

    for variant_id, history in evaluated_histories.items():
        variant_root = root / variant_id
        variant_root.mkdir(parents=True, exist_ok=True)
        history_copy = copy.deepcopy(history)
        history_copy.setdefault(
            "candidateVariantEngineVersion", CANDIDATE_VARIANT_ENGINE_VERSION
        )
        history_copy.setdefault("variantId", variant_id)
        config = SUPPORTED_CANDIDATE_VARIANTS[variant_id]
        history_copy.setdefault("variantRole", config["role"])
        history_copy.setdefault(
            "minPriceChange1hPct",
            float(config["minPriceChange1hPct"]),
        )
        _write_json_atomic(variant_root / "lifecycle_history.json", history_copy)

    return summary
