"""Stage 2 movement-viability analytics for candidate threshold variants.

This module is deliberately read-only with respect to scanner and candidate
lifecycle artifacts. It consumes Stage-1 candidate lifecycle histories and
writes a separate ``movement_viability/`` analysis bundle. No threshold is
selected automatically and no scanner decision is changed.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

from candidate_variants import (
    BASELINE_VARIANT_ID,
    CANDIDATE_VARIANTS,
    SUPPORTED_CANDIDATE_VARIANTS,
    load_candidate_variant_artifacts,
)

MOVEMENT_VIABILITY_VERSION = "1.0"
ANALYSIS_TIMEZONE = "Europe/Istanbul"
PRIMARY_MFE_THRESHOLD_PCT = 1.0
SECONDARY_MFE_THRESHOLDS_PCT = (2.0, 3.0, 5.0)
SHADOW_VARIANT_IDS = tuple(
    variant_id for variant_id in CANDIDATE_VARIANTS
    if variant_id != BASELINE_VARIANT_ID
)


def _variant_context(
    histories: Mapping[str, Mapping[str, Any]],
) -> tuple[tuple[str, ...], str, tuple[str, ...]]:
    """Resolve the active or frozen-legacy variant family from its artifacts."""
    variant_ids = tuple(
        variant_id for variant_id in SUPPORTED_CANDIDATE_VARIANTS
        if variant_id in histories
    ) or tuple(CANDIDATE_VARIANTS)
    declared_baselines = [
        variant_id for variant_id in variant_ids
        if histories.get(variant_id, {}).get("variantRole") == "BASELINE"
    ]
    if len(declared_baselines) > 1:
        raise ValueError("Candidate artifact birden fazla BASELINE variant içeriyor.")
    if declared_baselines:
        baseline_variant_id = declared_baselines[0]
    elif BASELINE_VARIANT_ID in variant_ids:
        baseline_variant_id = BASELINE_VARIANT_ID
    else:
        baseline_variant_id = min(
            variant_ids,
            key=lambda variant_id: float(
                SUPPORTED_CANDIDATE_VARIANTS[variant_id]["minPriceChange1hPct"]
            ),
        )
    shadow_variant_ids = tuple(
        variant_id for variant_id in variant_ids
        if variant_id != baseline_variant_id
    )
    return variant_ids, baseline_variant_id, shadow_variant_ids

LINEAGE_RETAINED_SAME_TIME = "RETAINED_SAME_TIME"
LINEAGE_RETAINED_DELAYED = "RETAINED_DELAYED"
LINEAGE_FULLY_EXCLUDED = "FULLY_EXCLUDED"


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _atomic_write_json(path: Path, value: Any) -> None:
    _atomic_write_text(
        path, json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    )


def _numeric(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _mean(values: Iterable[float]) -> float | None:
    values = list(values)
    return statistics.fmean(values) if values else None


def _median(values: Iterable[float]) -> float | None:
    values = list(values)
    return statistics.median(values) if values else None


def _percentile(values: Iterable[float], fraction: float) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * fraction
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _pct(numerator: float, denominator: float) -> float | None:
    if denominator <= 0:
        return None
    return numerator / denominator * 100.0


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def candidate_input_hashes(run_dir: Path | str) -> dict[str, str]:
    root = Path(run_dir) / "candidate_variants"
    if not root.is_dir():
        return {}
    hashes = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            hashes[str(path.relative_to(Path(run_dir)))] = _sha256_file(path)
    return hashes


def _signal_time_ms(record: Mapping[str, Any]) -> int | None:
    raw = record.get("signalTimeMs")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _local_day(record: Mapping[str, Any]) -> str | None:
    timezone_local = ZoneInfo(ANALYSIS_TIMEZONE)
    value = record.get("signalTimeUtc")
    if value:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone_local).date().isoformat()
        except (TypeError, ValueError):
            pass
    signal_ms = _signal_time_ms(record)
    if signal_ms is None:
        return None
    return datetime.fromtimestamp(
        signal_ms / 1000, timezone.utc
    ).astimezone(timezone_local).date().isoformat()


def _initial_value(record: Mapping[str, Any], key: str) -> Any:
    initial = record.get("initialSnapshot")
    if isinstance(initial, Mapping) and key in initial:
        return initial.get(key)
    fallback = {
        "setupType": "initialSetupType",
        "score": "initialScore",
        "opportunityType": "initialOpportunityType",
    }.get(key)
    return record.get(fallback) if fallback else record.get(key)


def _completed_4h(record: Mapping[str, Any]) -> bool:
    excursion = record.get("excursions", {}).get("4h", {})
    return (
        excursion.get("status") == "EVALUATED"
        and _numeric(excursion.get("mfePct")) is not None
        and _numeric(excursion.get("maePct")) is not None
    )


def _record_metrics(record: Mapping[str, Any]) -> dict[str, float | None]:
    excursion = record.get("excursions", {}).get("4h", {})
    outcome = record.get("outcomes", {}).get("4h", {})
    return {
        "mfe": _numeric(excursion.get("mfePct")),
        "mae": _numeric(excursion.get("maePct")),
        "return4h": (
            _numeric(outcome.get("returnPct"))
            if outcome.get("status") == "EVALUATED" else None
        ),
    }


def classify_mfe_success(mfe_pct: Any, threshold_pct: float = PRIMARY_MFE_THRESHOLD_PCT) -> bool | None:
    value = _numeric(mfe_pct)
    if value is None:
        return None
    return value >= float(threshold_pct)


def _trade_mfe_mae_ratio(mfe: float, mae: float) -> float:
    return mfe / max(abs(mae), 0.01)


def summarize_variant_records(records: list[Mapping[str, Any]]) -> dict[str, Any]:
    completed = [record for record in records if _completed_4h(record)]
    metrics = [_record_metrics(record) for record in completed]
    mfes = [item["mfe"] for item in metrics if item["mfe"] is not None]
    maes = [item["mae"] for item in metrics if item["mae"] is not None]
    returns = [item["return4h"] for item in metrics if item["return4h"] is not None]
    ratios = [
        _trade_mfe_mae_ratio(item["mfe"], item["mae"])
        for item in metrics
        if item["mfe"] is not None and item["mae"] is not None
    ]
    symbols = [str(record.get("symbol")) for record in records if record.get("symbol")]
    days = [day for day in (_local_day(record) for record in records) if day]
    completed_symbols = [
        str(record.get("symbol")) for record in completed if record.get("symbol")
    ]
    completed_days = [
        day for day in (_local_day(record) for record in completed) if day
    ]
    completed_count = len(completed)

    mean_mfe = _mean(mfes)
    mean_mae = _mean(maes)
    balance = (
        mean_mfe / abs(mean_mae)
        if mean_mfe is not None and mean_mae not in (None, 0)
        else None
    )
    summary = {
        "totalLifecycle": len(records),
        "completed4hLifecycle": completed_count,
        "pending4hLifecycle": len(records) - completed_count,
        "uniqueSymbolCount": len(set(symbols)),
        "uniqueSymbol": len(set(symbols)),
        "uniqueLocalTradingDayCount": len(set(days)),
        "uniqueLocalTradingDay": len(set(days)),
        "completedUniqueSymbolCount": len(set(completed_symbols)),
        "completedUniqueLocalTradingDayCount": len(set(completed_days)),
        "mfe1HitCount": sum(mfe >= 1.0 for mfe in mfes),
        "mfe1HitRatePct": _pct(sum(mfe >= 1.0 for mfe in mfes), completed_count),
        "mfe2HitCount": sum(mfe >= 2.0 for mfe in mfes),
        "mfe2HitRatePct": _pct(sum(mfe >= 2.0 for mfe in mfes), completed_count),
        "mfe3HitCount": sum(mfe >= 3.0 for mfe in mfes),
        "mfe3HitRatePct": _pct(sum(mfe >= 3.0 for mfe in mfes), completed_count),
        "mfe5HitCount": sum(mfe >= 5.0 for mfe in mfes),
        "mfe5HitRatePct": _pct(sum(mfe >= 5.0 for mfe in mfes), completed_count),
        "meanMfePct": mean_mfe,
        "medianMfePct": _median(mfes),
        "meanMaePct": mean_mae,
        "medianMaePct": _median(maes),
        "worstMaePct": min(maes) if maes else None,
        "p10MaePct": _percentile(maes, 0.10),
        "mae3Count": sum(mae <= -3.0 for mae in maes),
        "mae3RatePct": _pct(sum(mae <= -3.0 for mae in maes), completed_count),
        "mae5Count": sum(mae <= -5.0 for mae in maes),
        "mae5RatePct": _pct(sum(mae <= -5.0 for mae in maes), completed_count),
        "mae10Count": sum(mae <= -10.0 for mae in maes),
        "mae10RatePct": _pct(sum(mae <= -10.0 for mae in maes), completed_count),
        "evaluated4hCloseReturnCount": len(returns),
        "mean4hCloseReturnPct": _mean(returns),
        "median4hCloseReturnPct": _median(returns),
        "meanMfeToAbsMeanMae": balance,
        "medianTradeMfeMaeRatio": _median(ratios),
    }
    # Compatibility names used by the Stage-2 planning document example.
    summary["completedLifecycleCount"] = summary["completed4hLifecycle"]
    summary["uniqueDayCount"] = summary["uniqueLocalTradingDayCount"]
    return summary


def build_baseline_lineage(
    histories: Mapping[str, Mapping[str, Any]],
    *,
    baseline_variant_id: str | None = None,
    shadow_variant_ids: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    _, resolved_baseline, resolved_shadows = _variant_context(histories)
    baseline_variant_id = baseline_variant_id or resolved_baseline
    if shadow_variant_ids is None:
        shadow_variant_ids = resolved_shadows
    baseline_records = list(histories.get(baseline_variant_id, {}).get("signals", []))
    children_by_variant_parent: dict[str, dict[str, list[Mapping[str, Any]]]] = {
        variant_id: defaultdict(list) for variant_id in shadow_variant_ids
    }
    for variant_id in shadow_variant_ids:
        for child in histories.get(variant_id, {}).get("signals", []):
            parent_id = child.get("parentBaselineVariantLifecycleId")
            if parent_id:
                children_by_variant_parent[variant_id][str(parent_id)].append(child)
        for children in children_by_variant_parent[variant_id].values():
            children.sort(key=lambda record: _signal_time_ms(record) or 0)

    rows: list[dict[str, Any]] = []
    for baseline in baseline_records:
        baseline_id = str(baseline.get("signalId"))
        baseline_metrics = _record_metrics(baseline)
        baseline_completed = _completed_4h(baseline)
        baseline_success = (
            classify_mfe_success(baseline_metrics["mfe"])
            if baseline_completed else None
        )
        for variant_id in shadow_variant_ids:
            children = children_by_variant_parent[variant_id].get(baseline_id, [])
            first_child = children[0] if children else None
            if first_child is None:
                status = LINEAGE_FULLY_EXCLUDED
                delay = None
                child_metrics = {"mfe": None, "mae": None, "return4h": None}
            else:
                delay = _numeric(first_child.get("entryDelayFromBaselineMinutes"))
                if delay is None:
                    base_ms = _signal_time_ms(baseline)
                    child_ms = _signal_time_ms(first_child)
                    delay = (
                        max(0.0, (child_ms - base_ms) / 60_000)
                        if base_ms is not None and child_ms is not None else None
                    )
                status = (
                    LINEAGE_RETAINED_SAME_TIME
                    if delay == 0 else LINEAGE_RETAINED_DELAYED
                )
                child_metrics = _record_metrics(first_child)

            captured_failure = bool(
                baseline_completed and baseline_success is False
                and status == LINEAGE_FULLY_EXCLUDED
            )
            sacrificed_success = bool(
                baseline_completed and baseline_success is True
                and status == LINEAGE_FULLY_EXCLUDED
            )
            rows.append({
                "baselineLifecycleId": baseline_id,
                "symbol": baseline.get("symbol"),
                "baselineSignalTimeMs": _signal_time_ms(baseline),
                "baselineSignalTimeUtc": baseline.get("signalTimeUtc"),
                "baselineTradingDayLocal": _local_day(baseline),
                "baselineMfe4hPct": baseline_metrics["mfe"],
                "baselineMae4hPct": baseline_metrics["mae"],
                "baselineCompleted4h": baseline_completed,
                "baselineMfe1Success": baseline_success,
                "variantId": variant_id,
                "status": status,
                "entryDelayMinutes": delay,
                "childLifecycleCount": len(children),
                "childLifecycleIds": "|".join(
                    str(child.get("signalId")) for child in children
                ),
                "firstChildLifecycleId": (
                    first_child.get("signalId") if first_child else None
                ),
                "variantMfe4hPct": child_metrics["mfe"],
                "variantMae4hPct": child_metrics["mae"],
                "variant4hCloseReturnPct": child_metrics["return4h"],
                "capturedFailure": captured_failure,
                "sacrificedSuccess": sacrificed_success,
                "delayedFailure": bool(
                    baseline_completed and baseline_success is False
                    and status == LINEAGE_RETAINED_DELAYED
                ),
                "delayedSuccess": bool(
                    baseline_completed and baseline_success is True
                    and status == LINEAGE_RETAINED_DELAYED
                ),
            })
    return rows


def _delay_bucket(minutes: float | None) -> str | None:
    if minutes is None:
        return None
    if minutes <= 15:
        return "15m"
    if minutes <= 30:
        return "30m"
    if minutes <= 45:
        return "45m"
    return "60m+"


def build_lineage_reports(
    lineage_rows: list[Mapping[str, Any]],
    *,
    shadow_variant_ids: tuple[str, ...] | None = None,
) -> tuple[dict, dict, dict]:
    entry_delay_report = {}
    failure_capture_report = {}
    success_sacrifice_report = {}
    if shadow_variant_ids is None:
        shadow_variant_ids = tuple(dict.fromkeys(
            str(row["variantId"]) for row in lineage_rows if row.get("variantId")
        )) or SHADOW_VARIANT_IDS
    for variant_id in shadow_variant_ids:
        rows = [row for row in lineage_rows if row.get("variantId") == variant_id]
        delayed = [
            float(row["entryDelayMinutes"]) for row in rows
            if row.get("status") == LINEAGE_RETAINED_DELAYED
            and _numeric(row.get("entryDelayMinutes")) is not None
        ]
        delay_buckets = Counter(_delay_bucket(value) for value in delayed)
        entry_delay_report[variant_id] = {
            "baselineLifecycleCount": len(rows),
            "sameTimeEntryCount": sum(row.get("status") == LINEAGE_RETAINED_SAME_TIME for row in rows),
            "delayedEntryCount": sum(row.get("status") == LINEAGE_RETAINED_DELAYED for row in rows),
            "fullyExcludedCount": sum(row.get("status") == LINEAGE_FULLY_EXCLUDED for row in rows),
            "meanEntryDelayMinutes": _mean(delayed),
            "medianEntryDelayMinutes": _median(delayed),
            "p75EntryDelayMinutes": _percentile(delayed, 0.75),
            "maxEntryDelayMinutes": max(delayed) if delayed else None,
            "delayBuckets": {
                bucket: delay_buckets.get(bucket, 0)
                for bucket in ("15m", "30m", "45m", "60m+")
            },
        }
        completed_baseline = [row for row in rows if row.get("baselineCompleted4h")]
        failures = [row for row in completed_baseline if row.get("baselineMfe1Success") is False]
        successes = [row for row in completed_baseline if row.get("baselineMfe1Success") is True]
        captured = sum(bool(row.get("capturedFailure")) for row in failures)
        sacrificed = sum(bool(row.get("sacrificedSuccess")) for row in successes)
        failure_capture_report[variant_id] = {
            "totalBaselineFailures": len(failures),
            "fullyExcludedBaselineFailures": captured,
            "delayedFailureCount": sum(bool(row.get("delayedFailure")) for row in failures),
            "failureCapturePct": _pct(captured, len(failures)),
        }
        success_sacrifice_report[variant_id] = {
            "totalBaselineSuccesses": len(successes),
            "fullyExcludedBaselineSuccesses": sacrificed,
            "delayedSuccessCount": sum(bool(row.get("delayedSuccess")) for row in successes),
            "successSacrificePct": _pct(sacrificed, len(successes)),
        }
    return entry_delay_report, failure_capture_report, success_sacrifice_report


def _symbol_concentration(records: list[Mapping[str, Any]]) -> dict[str, Any]:
    completed = [record for record in records if _completed_4h(record)]
    counts = Counter(str(record.get("symbol")) for record in completed if record.get("symbol"))
    total = sum(counts.values())
    ordered = counts.most_common()
    repeated_records = sum(count for symbol, count in counts.items() if count > 1)
    mfe_by_symbol: dict[str, float] = defaultdict(float)
    for record in completed:
        symbol = str(record.get("symbol"))
        mfe = _record_metrics(record)["mfe"]
        if mfe is not None:
            mfe_by_symbol[symbol] += mfe
    total_mfe = sum(mfe_by_symbol.values())
    top_mfe = max(mfe_by_symbol.values()) if mfe_by_symbol else 0.0
    warning = bool(total and ordered and ordered[0][1] / total > 0.35)
    return {
        "completed4hLifecycle": len(completed),
        "uniqueSymbolCount": len(counts),
        "repeatedSymbolRatioPct": _pct(repeated_records, total),
        "topSymbol": ordered[0][0] if ordered else None,
        "topSymbolLifecycleSharePct": _pct(ordered[0][1], total) if ordered else None,
        "top3SymbolLifecycleSharePct": _pct(sum(value for _, value in ordered[:3]), total),
        "topSymbolMfeContributionPct": _pct(top_mfe, total_mfe),
        "concentrationWarning": warning,
        "warningCode": "CONCENTRATION_WARNING" if warning else None,
    }


def _oi_bucket(value: Any) -> str:
    number = _numeric(value)
    if number is None:
        return "UNAVAILABLE"
    if number < 0:
        return "OI_LT_0"
    if number < 1:
        return "OI_0_TO_1"
    if number < 3:
        return "OI_1_TO_3"
    if number < 5:
        return "OI_3_TO_5"
    return "OI_5_PLUS"


def _ema_bucket(value: Any) -> str:
    number = _numeric(value)
    if number is None:
        return "UNAVAILABLE"
    number = abs(number)
    if number < 1:
        return "LT_1_ATR"
    if number < 2:
        return "1_TO_2_ATR"
    if number < 2.5:
        return "2_TO_2_5_ATR"
    if number < 4:
        return "2_5_TO_4_ATR"
    return "4_PLUS_ATR"


def _rvol_bucket(value: Any) -> str:
    number = _numeric(value)
    if number is None:
        return "UNAVAILABLE"
    if number < 2:
        return "1_5_TO_2"
    if number < 3:
        return "2_TO_3"
    if number < 5:
        return "3_TO_5"
    return "5_PLUS"


def _taker_bucket(value: Any) -> str:
    number = _numeric(value)
    if number is None:
        return "UNAVAILABLE"
    if number < 48:
        return "LT_48"
    if number < 52:
        return "48_TO_52"
    if number < 57:
        return "52_TO_57"
    if number < 62:
        return "57_TO_62"
    return "62_PLUS"


def _score_bucket(value: Any) -> str:
    number = _numeric(value)
    if number is None:
        return "UNAVAILABLE"
    lower = int(number // 10) * 10
    upper = lower + 9
    return f"{lower:02d}_{upper:02d}"


def _group_metric_row(variant_id: str, dimension: str, bucket: str,
                      records: list[Mapping[str, Any]]) -> dict[str, Any]:
    summary = summarize_variant_records(records)
    return {
        "variantId": variant_id,
        "dimension": dimension,
        "bucket": bucket,
        "N": summary["completed4hLifecycle"],
        "mfe1HitRatePct": summary["mfe1HitRatePct"],
        "mfe3HitRatePct": summary["mfe3HitRatePct"],
        "meanMfePct": summary["meanMfePct"],
        "medianMfePct": summary["medianMfePct"],
        "meanMaePct": summary["meanMaePct"],
        "mae5RatePct": summary["mae5RatePct"],
        "mae10RatePct": summary["mae10RatePct"],
    }


def _group_records(records: list[Mapping[str, Any]], selector) -> dict[str, list[Mapping[str, Any]]]:
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        if not _completed_4h(record):
            continue
        groups[str(selector(record))].append(record)
    return groups


def _diagnostic_rows(
    histories: Mapping[str, Mapping[str, Any]],
    variant_ids: tuple[str, ...],
) -> dict[str, list[dict[str, Any]]]:
    files: dict[str, list[dict[str, Any]]] = {
        "ema": [], "rvol": [], "taker": [], "spot": [], "setup": [], "scores": []
    }
    for variant_id in variant_ids:
        records = list(histories.get(variant_id, {}).get("signals", []))
        definitions = {
            "ema": ("emaDistanceAtr", lambda record: _ema_bucket(_initial_value(record, "emaDistanceAtr"))),
            "rvol": ("relativeVolume15m", lambda record: _rvol_bucket(_initial_value(record, "relativeVolume15m"))),
            "taker": ("takerBuyShare1hPct", lambda record: _taker_bucket(_initial_value(record, "takerBuyShare1hPct"))),
            "spot": ("spotConfirmation", lambda record: str(_initial_value(record, "spotConfirmation") or "UNAVAILABLE")),
            "setup": ("setupType", lambda record: str(_initial_value(record, "setupType") or "UNAVAILABLE")),
        }
        for file_key, (dimension, selector) in definitions.items():
            for bucket, group in sorted(_group_records(records, selector).items()):
                files[file_key].append(_group_metric_row(variant_id, dimension, bucket, group))
        for bucket, group in sorted(_group_records(
                records, lambda record: str(_initial_value(record, "opportunityType") or "UNAVAILABLE")).items()):
            files["setup"].append(_group_metric_row(
                variant_id, "opportunityType", bucket, group
            ))

        # Legacy score plus four shadow scores and signal sequence are diagnostics.
        for bucket, group in sorted(_group_records(
                records, lambda record: _score_bucket(_initial_value(record, "score"))).items()):
            files["scores"].append(_group_metric_row(variant_id, "legacyScore", bucket, group))
        for score_name in ("opportunity", "setupQuality", "risk", "confidence"):
            def select_shadow(record, name=score_name):
                scores = _initial_value(record, "scores")
                value = scores.get(name) if isinstance(scores, Mapping) else None
                return _score_bucket(value)
            for bucket, group in sorted(_group_records(records, select_shadow).items()):
                files["scores"].append(_group_metric_row(
                    variant_id, f"shadowScore:{score_name}", bucket, group
                ))

        ordered = sorted(records, key=lambda record: (str(record.get("symbol")), _signal_time_ms(record) or 0))
        sequence_by_id = {}
        counters: dict[str, int] = defaultdict(int)
        for record in ordered:
            symbol = str(record.get("symbol"))
            counters[symbol] += 1
            sequence_by_id[str(record.get("signalId"))] = counters[symbol]
        for bucket, group in sorted(_group_records(
                records, lambda record: str(sequence_by_id.get(str(record.get("signalId")), "UNAVAILABLE"))).items()):
            files["scores"].append(_group_metric_row(variant_id, "signalSequence", bucket, group))
    return files


def _oi_subgroup_rows(
    histories: Mapping[str, Mapping[str, Any]],
    variant_ids: tuple[str, ...],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for variant_id in variant_ids:
        records = list(histories.get(variant_id, {}).get("signals", []))
        groups = _group_records(
            records, lambda record: _oi_bucket(_initial_value(record, "openInterestChange1hPct"))
        )
        for bucket, group in sorted(groups.items()):
            summary = summarize_variant_records(group)
            rows.append({
                "variantId": variant_id,
                "oiBucket": bucket,
                "N": summary["completed4hLifecycle"],
                "mfe1HitRatePct": summary["mfe1HitRatePct"],
                "mfe3HitRatePct": summary["mfe3HitRatePct"],
                "meanMfePct": summary["meanMfePct"],
                "medianMfePct": summary["medianMfePct"],
                "meanMaePct": summary["meanMaePct"],
                "mae5RatePct": summary["mae5RatePct"],
                "mae10RatePct": summary["mae10RatePct"],
            })
    return rows


def _daily_rows(
    histories: Mapping[str, Mapping[str, Any]],
    variant_ids: tuple[str, ...],
    baseline_variant_id: str,
) -> list[dict[str, Any]]:
    # Build a complete local-day × variant matrix. The day universe is based on
    # every lifecycle (including pending records) so pending-only days remain
    # visible instead of disappearing from the robustness report.
    all_days = sorted({
        day
        for variant_id in variant_ids
        for record in histories.get(variant_id, {}).get("signals", [])
        for day in [_local_day(record)]
        if day
    })
    records_by_variant_day: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for variant_id in variant_ids:
        for record in histories.get(variant_id, {}).get("signals", []):
            day = _local_day(record)
            if day:
                records_by_variant_day[(variant_id, day)].append(record)

    baseline_by_day = {
        day: summarize_variant_records(
            records_by_variant_day.get((baseline_variant_id, day), [])
        )
        for day in all_days
    }

    rows: list[dict[str, Any]] = []
    for day in all_days:
        baseline = baseline_by_day[day]
        baseline_available = baseline["completed4hLifecycle"] > 0
        for variant_id in variant_ids:
            records = records_by_variant_day.get((variant_id, day), [])
            summary = summarize_variant_records(records)
            has_candidates = summary["completed4hLifecycle"] > 0
            comparator_available = (
                variant_id != baseline_variant_id
                and has_candidates
                and baseline_available
            )
            rows.append({
                "tradingDayLocal": day,
                "variantId": variant_id,
                "N": summary["completed4hLifecycle"],
                "hasCandidates": has_candidates,
                "mfe1HitRatePct": summary["mfe1HitRatePct"],
                "mfe3HitRatePct": summary["mfe3HitRatePct"],
                "meanMfePct": summary["meanMfePct"],
                "medianMfePct": summary["medianMfePct"],
                "meanMaePct": summary["meanMaePct"],
                "variantBeatsBaselineMfe1Rate": (
                    summary["mfe1HitRatePct"] > baseline["mfe1HitRatePct"]
                    if comparator_available else None
                ),
                "variantBeatsBaselineMeanMfe": (
                    summary["meanMfePct"] > baseline["meanMfePct"]
                    if comparator_available else None
                ),
                "variantHasWorseMae": (
                    summary["meanMaePct"] < baseline["meanMaePct"]
                    if comparator_available
                    and summary["meanMaePct"] is not None
                    and baseline["meanMaePct"] is not None
                    else None
                ),
            })
    return rows


def _write_csv(path: Path, rows: list[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames: list[str] = []
    seen = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                fieldnames.append(key)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        if fieldnames:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        else:
            handle.write("")
    os.replace(temporary, path)


def build_movement_viability_analysis_from_histories(histories: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    variant_ids, baseline_variant_id, shadow_variant_ids = _variant_context(histories)
    variant_summary = {
        variant_id: summarize_variant_records(
            list(histories.get(variant_id, {}).get("signals", []))
        )
        for variant_id in variant_ids
    }
    lineage_rows = build_baseline_lineage(
        histories,
        baseline_variant_id=baseline_variant_id,
        shadow_variant_ids=shadow_variant_ids,
    )
    entry_delay, failure_capture, success_sacrifice = build_lineage_reports(
        lineage_rows, shadow_variant_ids=shadow_variant_ids,
    )
    for variant_id in shadow_variant_ids:
        failure = failure_capture[variant_id].get("failureCapturePct")
        sacrifice = success_sacrifice[variant_id].get("successSacrificePct")
        variant_summary[variant_id].update({
            **entry_delay[variant_id],
            **failure_capture[variant_id],
            **success_sacrifice[variant_id],
            "candidateEfficiencyPctPoints": (
                failure - sacrifice
                if failure is not None and sacrifice is not None else None
            ),
        })
    variant_summary[baseline_variant_id].update({
        "failureCapturePct": None,
        "successSacrificePct": None,
        "candidateEfficiencyPctPoints": None,
        "sameTimeEntryCount": None,
        "delayedEntryCount": None,
        "fullyExcludedCount": None,
    })

    tail_risk = {
        variant_id: {
            key: value for key, value in summary.items()
            if key in {
                "completed4hLifecycle", "meanMaePct", "medianMaePct", "worstMaePct",
                "p10MaePct", "mae3Count", "mae3RatePct", "mae5Count", "mae5RatePct",
                "mae10Count", "mae10RatePct", "meanMfeToAbsMeanMae",
                "medianTradeMfeMaeRatio",
            }
        }
        for variant_id, summary in variant_summary.items()
    }
    concentration = {
        variant_id: _symbol_concentration(
            list(histories.get(variant_id, {}).get("signals", []))
        )
        for variant_id in variant_ids
    }
    daily_rows = _daily_rows(histories, variant_ids, baseline_variant_id)
    oi_rows = _oi_subgroup_rows(histories, variant_ids)
    diagnostics = _diagnostic_rows(histories, variant_ids)

    comparison_rows = []
    for variant_id in variant_ids:
        config = SUPPORTED_CANDIDATE_VARIANTS[variant_id]
        history_metadata = histories.get(variant_id, {})
        summary = variant_summary[variant_id]
        comparison_rows.append({
            "variantId": variant_id,
            "role": history_metadata.get("variantRole", config["role"]),
            "minPriceChange1hPct": history_metadata.get(
                "minPriceChange1hPct", config["minPriceChange1hPct"]
            ),
            "N": summary["completed4hLifecycle"],
            "totalLifecycle": summary["totalLifecycle"],
            "pending4hLifecycle": summary["pending4hLifecycle"],
            "uniqueSymbolCount": summary["uniqueSymbolCount"],
            "uniqueLocalTradingDayCount": summary["uniqueLocalTradingDayCount"],
            "mfe1HitRatePct": summary["mfe1HitRatePct"],
            "mfe2HitRatePct": summary["mfe2HitRatePct"],
            "mfe3HitRatePct": summary["mfe3HitRatePct"],
            "mfe5HitRatePct": summary["mfe5HitRatePct"],
            "meanMfePct": summary["meanMfePct"],
            "medianMfePct": summary["medianMfePct"],
            "meanMaePct": summary["meanMaePct"],
            "medianMaePct": summary["medianMaePct"],
            "mae3RatePct": summary["mae3RatePct"],
            "mae5RatePct": summary["mae5RatePct"],
            "mae10RatePct": summary["mae10RatePct"],
            "mean4hCloseReturnPct": summary["mean4hCloseReturnPct"],
            "median4hCloseReturnPct": summary["median4hCloseReturnPct"],
            "failureCapturePct": summary.get("failureCapturePct"),
            "successSacrificePct": summary.get("successSacrificePct"),
            "candidateEfficiencyPctPoints": summary.get("candidateEfficiencyPctPoints"),
        })

    return {
        "variantSummary": variant_summary,
        "variantComparisonRows": comparison_rows,
        "baselineLineageRows": lineage_rows,
        "entryDelayReport": entry_delay,
        "failureCaptureReport": failure_capture,
        "successSacrificeReport": success_sacrifice,
        "tailRiskReport": tail_risk,
        "dailyRobustnessRows": daily_rows,
        "symbolConcentration": concentration,
        "oiSubgroupRows": oi_rows,
        "diagnosticRows": diagnostics,
    }



def build_movement_viability_analysis(run_dir: Path | str) -> dict[str, Any]:
    run_dir = Path(run_dir).resolve()
    bundle = load_candidate_variant_artifacts(run_dir)
    if bundle is None:
        raise ValueError("movement viability için candidate_variants artifact'i bulunamadı.")
    return build_movement_viability_analysis_from_histories(bundle["histories"])


def write_movement_viability_artifacts(
        run_dir: Path | str,
        analysis: Mapping[str, Any] | None = None,
        *, output_dir: Path | str | None = None) -> Path:
    run_dir = Path(run_dir).resolve()
    before = candidate_input_hashes(run_dir)
    analysis = dict(analysis or build_movement_viability_analysis(run_dir))
    root = Path(output_dir).resolve() if output_dir else run_dir / "movement_viability"
    root.mkdir(parents=True, exist_ok=True)

    manifest = {
        "movementViabilityVersion": MOVEMENT_VIABILITY_VERSION,
        "analysisTimezone": ANALYSIS_TIMEZONE,
        "sourceRun": str(run_dir),
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "primaryMovementViabilityTarget": "4H_MFE_GTE_1PCT",
        "secondaryMfeThresholdsPct": list(SECONDARY_MFE_THRESHOLDS_PCT),
        "sourceCandidateArtifactHashes": before,
        "sourceArtifactsMutated": False,
        "decisionImpact": "ANALYSIS_ONLY",
        "thresholdSelectionPolicy": "NO_AUTOMATIC_SELECTION",
        "comparativeResult": "REPORT_ONLY",
    }
    _atomic_write_json(root / "manifest.json", manifest)
    _atomic_write_json(root / "variant_summary.json", analysis["variantSummary"])
    _write_csv(root / "variant_comparison.csv", analysis["variantComparisonRows"])
    _write_csv(root / "baseline_lineage.csv", analysis["baselineLineageRows"])
    _atomic_write_json(root / "entry_delay_report.json", analysis["entryDelayReport"])
    _atomic_write_json(root / "failure_capture_report.json", analysis["failureCaptureReport"])
    _atomic_write_json(root / "success_sacrifice_report.json", analysis["successSacrificeReport"])
    _atomic_write_json(root / "tail_risk_report.json", analysis["tailRiskReport"])
    _write_csv(root / "daily_robustness.csv", analysis["dailyRobustnessRows"])
    _write_csv(
        root / "symbol_concentration.csv",
        [
            {"variantId": variant_id, **values}
            for variant_id, values in analysis["symbolConcentration"].items()
        ],
    )
    _write_csv(root / "oi_subgroups.csv", analysis["oiSubgroupRows"])
    for name, rows in analysis["diagnosticRows"].items():
        _write_csv(root / "diagnostic_buckets" / f"{name}.csv", rows)

    after = candidate_input_hashes(run_dir)
    if before != after:
        raise RuntimeError("Movement viability analizi candidate source artifact'lerini değiştirdi.")
    # Re-write manifest only to explicitly prove post-write source immutability.
    manifest["sourceArtifactsMutated"] = False
    manifest["sourceCandidateArtifactHashesAfter"] = after
    _atomic_write_json(root / "manifest.json", manifest)
    return root


def run_movement_viability(run_dir: Path | str, *, output_dir: Path | str | None = None) -> Path:
    analysis = build_movement_viability_analysis(run_dir)
    return write_movement_viability_artifacts(run_dir, analysis, output_dir=output_dir)


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ParmTrade Stage 2 movement viability analytics")
    parser.add_argument("--run", required=True, help="Stage-1 candidate artifact içeren run klasörü")
    parser.add_argument("--output", help="Opsiyonel movement_viability çıktı klasörü")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    root = run_movement_viability(args.run, output_dir=args.output)
    print(f"Movement viability klasörü: {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
