"""Stage-3 reporting for frozen 5m micro vs 15m V0.2 signals.

This module is analysis-only: it reads validated signal/outcome artifacts and
writes deterministic JSON/CSV reports. It does not create signals, thresholds,
states, entries, outcomes or trading rules.
"""
from __future__ import annotations

import copy
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
from statistics import fmean, median
from typing import Iterable, Mapping, Sequence

from artifact_catalog import artifact_exists, logical_artifact_sha256, open_artifact_text

from .micro_fast_giveback import (
    COMPARISON_BASIS_5M,
    MICRO_LAGS_15M,
    MICRO_LEADS_15M,
    MICRO_ONLY,
    MICRO_REVERSAL_SIGNALS_FILENAME,
    MICRO_SAME_TIME_15M,
    OUTCOME_COMPLETE,
    SHORT_MFE_THRESHOLDS_PCT,
    SHORT_OUTCOME_HORIZONS_MINUTES,
    MicroReversalSignalStore,
)
from .micro_reversal import build_watch_id
from .v02_reversal import V02_PATH_FILENAME
from .v02_outcomes import (
    V02_REVERSAL_5M_OUTCOMES_FILENAME,
    V02Reversal5mOutcomeStore,
)


MICRO_COMPARISON_JSON_FILENAME = "micro_reversal_comparison.json"
MICRO_COMPARISON_CSV_FILENAME = "micro_reversal_comparison.csv"
MICRO_COMPARISON_SCHEMA_VERSION = "1.2"
MICRO_COMPARISON_ENGINE_VERSION = "1.2-full-outer-all-outcomes-analysis-only"
V02_ONLY = "V02_ONLY"


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _percentile(numbers: Sequence[float], quantile: float) -> float:
    ordered = sorted(numbers)
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _stats(values: Iterable[float | int]) -> dict[str, float | int | None]:
    numbers = [float(value) for value in values]
    if not numbers:
        return {
            "count": 0, "mean": None, "median": None, "p75": None,
            "p90": None, "min": None, "max": None,
        }
    return {
        "count": len(numbers), "mean": fmean(numbers), "median": median(numbers),
        "p75": _percentile(numbers, 0.75), "p90": _percentile(numbers, 0.90),
        "min": min(numbers), "max": max(numbers),
    }


def _rate(count: int, denominator: int) -> float | None:
    return None if denominator == 0 else count / denominator


def read_v02_comparison_source(
    path: str | Path,
) -> tuple[tuple[dict[str, object], ...], tuple[dict[str, object], ...], str | None]:
    """Read FAST_GIVEBACK events and STALL episodes from the frozen V0.2 sidecar."""
    source = Path(path)
    if not artifact_exists(source):
        return (), (), None
    events: dict[str, dict[str, object]] = {}
    stalls: dict[str, dict[str, object]] = {}
    with open_artifact_text(source) as handle:
        lines = handle.read().splitlines()
    for number, raw in enumerate(lines, 1):
        if not raw.strip():
            raise ValueError(f"V0.2 sidecar {number}: boş satır")
        row = json.loads(raw)
        bridge = row.get("microReversalV02")
        if not isinstance(bridge, Mapping):
            raise ValueError(f"V0.2 sidecar {number}: bridge mapping değil")
        lifecycle_id = row.get("lifecycleId")
        symbol = row.get("symbol")
        episode_time = bridge.get("episodeTimeMs")
        if episode_time is None:
            continue
        if not isinstance(lifecycle_id, str) or not lifecycle_id:
            raise ValueError(f"V0.2 sidecar {number}: lifecycleId bozuk")
        if not isinstance(symbol, str) or not symbol:
            raise ValueError(f"V0.2 sidecar {number}: symbol bozuk")
        if isinstance(episode_time, bool) or not isinstance(episode_time, int):
            raise ValueError(f"V0.2 sidecar {number}: episodeTimeMs bozuk")
        watch_id = build_watch_id(lifecycle_id, episode_time)
        if bridge.get("episodeId") not in {None, watch_id}:
            raise ValueError(f"V0.2 sidecar {number}: episodeId/watchId uyuşmuyor")
        state_events = bridge.get("stateEvents")
        if not isinstance(state_events, list) or any(not isinstance(x, str) for x in state_events):
            raise ValueError(f"V0.2 sidecar {number}: stateEvents bozuk")
        if "STALL" in state_events:
            stalls[watch_id] = {
                "watchId": watch_id, "lifecycleId": lifecycle_id,
                "symbol": symbol, "episodeTimeMs": episode_time,
            }
        if bridge.get("fastGiveback") is not True:
            continue
        signal_time = bridge.get("fastGivebackTimeMs")
        entry_price = bridge.get("fastGivebackEntryPrice")
        if isinstance(signal_time, bool) or not isinstance(signal_time, int):
            raise ValueError(f"V0.2 sidecar {number}: FAST_GIVEBACK zamanı bozuk")
        if (
            isinstance(entry_price, bool) or not isinstance(entry_price, (int, float))
            or not math.isfinite(float(entry_price)) or float(entry_price) <= 0.0
        ):
            raise ValueError(f"V0.2 sidecar {number}: FAST_GIVEBACK entry bozuk")
        event = {
            "watchId": watch_id, "lifecycleId": lifecycle_id, "symbol": symbol,
            "episodeTimeMs": episode_time, "v02SignalTimeMs": signal_time,
            "v02EntryPrice": float(entry_price),
        }
        previous = events.get(watch_id)
        if previous is not None and previous != event:
            raise ValueError(f"V0.2 sidecar duplicate FAST_GIVEBACK çelişkisi: {watch_id}")
        events[watch_id] = event
    return (
        tuple(copy.deepcopy(events[key]) for key in sorted(events)),
        tuple(copy.deepcopy(stalls[key]) for key in sorted(stalls)),
        logical_artifact_sha256(source),
    )


def _derived_v02_events(rows: Sequence[Mapping]) -> tuple[dict[str, object], ...]:
    return tuple({
        "watchId": row["watchId"], "lifecycleId": row["lifecycleId"],
        "symbol": row["symbol"], "episodeTimeMs": row["episodeTimeMs"],
        "v02SignalTimeMs": row["v02SignalTimeMs"],
        "v02EntryPrice": row["v02EntryPrice"],
    } for row in rows if row["v02SignalTimeMs"] is not None)


def _fallback_v02_events(
    micro_rows: Sequence[Mapping], v02_outcome_rows: Sequence[Mapping],
) -> tuple[dict[str, object], ...]:
    events = {str(row["watchId"]): dict(row) for row in _derived_v02_events(micro_rows)}
    for row in v02_outcome_rows:
        event = {
            "watchId": row["watchId"], "lifecycleId": row["lifecycleId"],
            "symbol": row["symbol"], "episodeTimeMs": row["episodeTimeMs"],
            "v02SignalTimeMs": row["v02SignalTimeMs"],
            "v02EntryPrice": row["v02EntryPrice"],
        }
        previous = events.get(str(row["watchId"]))
        if previous is not None and previous != event:
            raise ValueError(f"Fallback V0.2 event identity uyuşmuyor: {row['watchId']}")
        events[str(row["watchId"])] = event
    return tuple(copy.deepcopy(events[key]) for key in sorted(events))


def _full_outer_join(
    micro_rows: Sequence[Mapping], v02_events: Sequence[Mapping],
    v02_outcome_rows: Sequence[Mapping] = (),
) -> list[dict[str, object]]:
    micro_by_id = {str(row["watchId"]): copy.deepcopy(dict(row)) for row in micro_rows}
    v02_by_id = {str(row["watchId"]): copy.deepcopy(dict(row)) for row in v02_events}
    outcome_by_id = {
        str(row["watchId"]): copy.deepcopy(dict(row)) for row in v02_outcome_rows
    }
    orphan_outcomes = set(outcome_by_id) - set(v02_by_id)
    if orphan_outcomes:
        raise ValueError(
            f"V0.2 outcome event sidecar'da yok: {sorted(orphan_outcomes)[0]}"
        )
    joined = []
    for watch_id in sorted(set(micro_by_id) | set(v02_by_id)):
        micro = micro_by_id.get(watch_id)
        v02 = v02_by_id.get(watch_id)
        outcome_row = outcome_by_id.get(watch_id)
        if v02 is not None and outcome_row is not None:
            for name in (
                "lifecycleId", "symbol", "episodeTimeMs",
                "v02SignalTimeMs", "v02EntryPrice",
            ):
                if outcome_row[name] != v02[name]:
                    raise ValueError(
                        f"V0.2 event/outcome identity uyuşmuyor: {watch_id}/{name}"
                    )
        if micro is not None and v02 is not None:
            for micro_name, event_name in (
                ("lifecycleId", "lifecycleId"), ("symbol", "symbol"),
                ("episodeTimeMs", "episodeTimeMs"),
            ):
                if micro[micro_name] != v02[event_name]:
                    raise ValueError(f"Full outer join episode identity uyuşmuyor: {watch_id}")
            if micro["v02SignalTimeMs"] is not None and (
                micro["v02SignalTimeMs"] != v02["v02SignalTimeMs"]
                or float(micro["v02EntryPrice"]) != float(v02["v02EntryPrice"])
            ):
                raise ValueError(f"Signal/sidecar V0.2 comparator uyuşmuyor: {watch_id}")
            lead = (int(v02["v02SignalTimeMs"]) - int(micro["microSignalTimeMs"])) // 60_000
            classification = (
                MICRO_SAME_TIME_15M if lead == 0
                else MICRO_LEADS_15M if lead > 0 else MICRO_LAGS_15M
            )
            improvement = (
                float(micro["microEntryPrice"]) - float(v02["v02EntryPrice"])
            ) / float(v02["v02EntryPrice"]) * 100.0
        elif micro is not None:
            lead = improvement = None
            classification = MICRO_ONLY
        else:
            lead = improvement = None
            classification = V02_ONLY
        joined.append({
            "watchId": watch_id, "micro": micro, "v02": v02,
            "v02Outcome": (
                copy.deepcopy(outcome_row["v02Outcome"])
                if outcome_row is not None else
                copy.deepcopy(micro.get("v02Outcome"))
                if micro is not None and v02 is not None else None
            ),
            "pairingClassification": classification,
            "leadTimeVs15mMinutes": lead,
            "shortEntryImprovementPct": improvement,
        })
    return joined


def _complete_horizon(outcome: Mapping | None, minutes: int) -> Mapping | None:
    if not isinstance(outcome, Mapping):
        return None
    value = outcome.get("horizons", {}).get(f"{minutes}m")
    return value if isinstance(value, Mapping) and value.get("quality") == OUTCOME_COMPLETE else None


def _leg_horizon_summary(rows: Sequence[Mapping], field: str, minutes: int) -> dict[str, object]:
    values = [
        horizon for row in rows
        if (horizon := _complete_horizon(row.get(field), minutes)) is not None
    ]
    thresholds = {}
    for threshold in SHORT_MFE_THRESHOLDS_PCT:
        name = f"mfeAtLeast{int(threshold)}Pct"
        hits = sum(value[name] is True for value in values)
        thresholds[f"mfeAtLeast{int(threshold)}Pct"] = {
            "hitCount": hits, "eligibleCount": len(values),
            "hitRate": _rate(hits, len(values)),
        }
    return {
        "completeCount": len(values),
        "shortMfePct": _stats(value["shortMfePct"] for value in values),
        "shortMaePct": _stats(value["shortMaePct"] for value in values),
        "thresholds": thresholds,
    }


def _paired_horizon_summary(rows: Sequence[Mapping], minutes: int) -> dict[str, object]:
    pairs = []
    for row in rows:
        micro = _complete_horizon(row.get("microOutcome"), minutes)
        v02 = _complete_horizon(row.get("v02Outcome"), minutes)
        if micro is not None and v02 is not None:
            pairs.append((micro, v02))
    micro_mfe_better = sum(float(m["shortMfePct"]) > float(v["shortMfePct"]) for m, v in pairs)
    v02_mfe_better = sum(float(m["shortMfePct"]) < float(v["shortMfePct"]) for m, v in pairs)
    mfe_equal = len(pairs) - micro_mfe_better - v02_mfe_better
    micro_mae_better = sum(float(m["shortMaePct"]) > float(v["shortMaePct"]) for m, v in pairs)
    v02_mae_better = sum(float(m["shortMaePct"]) < float(v["shortMaePct"]) for m, v in pairs)
    mae_equal = len(pairs) - micro_mae_better - v02_mae_better
    thresholds = {}
    for threshold in SHORT_MFE_THRESHOLDS_PCT:
        name = f"mfeAtLeast{int(threshold)}Pct"
        micro_hits = sum(m[name] is True for m, _ in pairs)
        v02_hits = sum(v[name] is True for _, v in pairs)
        thresholds[name] = {
            "eligiblePairCount": len(pairs),
            "microHitCount": micro_hits, "v02HitCount": v02_hits,
            "microHitRate": _rate(micro_hits, len(pairs)),
            "v02HitRate": _rate(v02_hits, len(pairs)),
            "hitRateDeltaMicroMinusV02": (
                None if not pairs else (micro_hits - v02_hits) / len(pairs)
            ),
            "microOnlyHitCount": sum(m[name] is True and v[name] is False for m, v in pairs),
            "v02OnlyHitCount": sum(m[name] is False and v[name] is True for m, v in pairs),
            "bothHitCount": sum(m[name] is True and v[name] is True for m, v in pairs),
            "neitherHitCount": sum(m[name] is False and v[name] is False for m, v in pairs),
        }
    return {
        "eligiblePairCount": len(pairs),
        "microShortMfePct": _stats(m["shortMfePct"] for m, _ in pairs),
        "v02ShortMfePct": _stats(v["shortMfePct"] for _, v in pairs),
        "shortMfeDeltaPctPointsMicroMinusV02": _stats(
            float(m["shortMfePct"]) - float(v["shortMfePct"]) for m, v in pairs
        ),
        "mfeWinnerCounts": {
            "microBetter": micro_mfe_better, "same": mfe_equal, "v02Better": v02_mfe_better,
        },
        "microShortMaePct": _stats(m["shortMaePct"] for m, _ in pairs),
        "v02ShortMaePct": _stats(v["shortMaePct"] for _, v in pairs),
        "shortMaeDeltaPctPointsMicroMinusV02": _stats(
            float(m["shortMaePct"]) - float(v["shortMaePct"]) for m, v in pairs
        ),
        "maeWinnerCounts": {
            "microBetter": micro_mae_better, "same": mae_equal, "v02Better": v02_mae_better,
        },
        "thresholds": thresholds,
    }


def _episode_row(joined: Mapping) -> dict[str, object]:
    micro = joined.get("micro")
    v02 = joined.get("v02")
    identity = micro if isinstance(micro, Mapping) else v02
    if not isinstance(identity, Mapping):
        raise ValueError("Comparison join identity eksik.")
    micro_outcome = None if micro is None else micro["microOutcome"]
    v02_outcome = joined.get("v02Outcome")
    result = {
        "watchId": joined["watchId"], "lifecycleId": identity["lifecycleId"],
        "symbol": identity["symbol"], "episodeTimeMs": identity["episodeTimeMs"],
        "microStallTimeMs": None if micro is None else micro["microStallTimeMs"],
        "microSignalTimeMs": None if micro is None else micro["microSignalTimeMs"],
        "v02SignalTimeMs": None if v02 is None else v02["v02SignalTimeMs"],
        "pairingClassification": joined["pairingClassification"],
        "leadTimeVs15mMinutes": joined["leadTimeVs15mMinutes"],
        "microEntryPrice": None if micro is None else micro["microEntryPrice"],
        "v02EntryPrice": None if v02 is None else v02["v02EntryPrice"],
        "shortEntryImprovementPct": joined["shortEntryImprovementPct"],
        "v02StateAtTrigger": None if micro is None else micro["v02StateAtTrigger"],
        "comparisonBasis": COMPARISON_BASIS_5M,
        "microOutcomeStatus": None if micro_outcome is None else micro_outcome["status"],
        "v02OutcomeStatus": None if v02_outcome is None else v02_outcome["status"],
    }
    for suffix in ("Mfe", "1Pct", "2Pct", "3Pct"):
        source_name = f"timeToShort{suffix}Minutes"
        result[f"microTimeToShort{suffix}Minutes"] = (
            None if micro_outcome is None else micro_outcome[source_name]
        )
        result[f"v02TimeToShort{suffix}Minutes"] = (
            None if v02_outcome is None else v02_outcome[source_name]
        )
    horizons = {}
    for minutes in SHORT_OUTCOME_HORIZONS_MINUTES:
        micro_horizon = (
            None if micro_outcome is None
            else micro_outcome["horizons"][f"{minutes}m"]
        )
        v02_horizon = (
            None if v02_outcome is None
            else v02_outcome["horizons"][f"{minutes}m"]
        )
        horizons[f"{minutes}m"] = {
            "micro": copy.deepcopy(micro_horizon), "v02": copy.deepcopy(v02_horizon),
            "shortMfeDeltaPctPointsMicroMinusV02": (
                float(micro_horizon["shortMfePct"]) - float(v02_horizon["shortMfePct"])
                if micro_horizon is not None and micro_horizon["quality"] == OUTCOME_COMPLETE
                and v02_horizon is not None and v02_horizon["quality"] == OUTCOME_COMPLETE else None
            ),
            "shortMaeDeltaPctPointsMicroMinusV02": (
                float(micro_horizon["shortMaePct"]) - float(v02_horizon["shortMaePct"])
                if micro_horizon is not None and micro_horizon["quality"] == OUTCOME_COMPLETE
                and v02_horizon is not None and v02_horizon["quality"] == OUTCOME_COMPLETE else None
            ),
        }
    result["horizons"] = horizons
    return result


def build_micro_reversal_comparison(
    rows: Sequence[Mapping], *, source_sha256: str | None,
    v02_events: Sequence[Mapping] | None = None,
    v02_outcome_rows: Sequence[Mapping] = (),
    v02_source_sha256: str | None = None,
    v02_outcome_source_sha256: str | None = None,
    v02_stall_episodes: Sequence[Mapping] = (),
) -> dict[str, object]:
    ordered = sorted(
        (copy.deepcopy(dict(row)) for row in rows), key=lambda row: str(row["watchId"])
    )
    effective_v02_events = (
        _fallback_v02_events(ordered, v02_outcome_rows) if v02_events is None
        else tuple(copy.deepcopy(dict(event)) for event in v02_events)
    )
    joined = _full_outer_join(ordered, effective_v02_events, v02_outcome_rows)
    paired_joined = [item for item in joined if item["micro"] is not None and item["v02"] is not None]
    paired = []
    for item in paired_joined:
        row = copy.deepcopy(item["micro"])
        row["v02Outcome"] = copy.deepcopy(item["v02Outcome"])
        paired.append(row)
    v02_all = [
        {"v02Outcome": copy.deepcopy(item["v02Outcome"])}
        for item in joined if item["v02"] is not None
    ]
    micro_only = [item["micro"] for item in joined if item["pairingClassification"] == MICRO_ONLY]
    v02_only = [
        {"v02Outcome": copy.deepcopy(item["v02Outcome"])}
        for item in joined if item["pairingClassification"] == V02_ONLY
    ]
    classifications = (
        MICRO_ONLY, V02_ONLY, MICRO_LEADS_15M,
        MICRO_SAME_TIME_15M, MICRO_LAGS_15M,
    )
    horizons = {}
    for minutes in SHORT_OUTCOME_HORIZONS_MINUTES:
        horizons[f"{minutes}m"] = {
            "microAllSignals": _leg_horizon_summary(ordered, "microOutcome", minutes),
            "v02AllSignals": _leg_horizon_summary(v02_all, "v02Outcome", minutes),
            "v02AllPairedSignals": _leg_horizon_summary(paired, "v02Outcome", minutes),
            "pairedSameCohort": _paired_horizon_summary(paired, minutes),
        }
    positive_improvement = sum(
        float(item["shortEntryImprovementPct"]) > 0.0 for item in paired_joined
    )
    timing_names = (
        "timeToShortMfeMinutes", "timeToShort1PctMinutes",
        "timeToShort2PctMinutes", "timeToShort3PctMinutes",
    )
    bucket_names = (
        "5M_EARLY", "10M_EARLY", "15M_EARLY", "OTHER_MICRO_LEAD",
        "SAME_TIME", "MICRO_LAGS_15M", MICRO_ONLY, V02_ONLY,
    )

    def bucket_name(item: Mapping) -> str:
        classification = item["pairingClassification"]
        lead = item["leadTimeVs15mMinutes"]
        if classification == MICRO_ONLY:
            return MICRO_ONLY
        if classification == V02_ONLY:
            return V02_ONLY
        if classification == MICRO_SAME_TIME_15M:
            return "SAME_TIME"
        if classification == MICRO_LAGS_15M:
            return "MICRO_LAGS_15M"
        return f"{lead}M_EARLY" if lead in {5, 10, 15} else "OTHER_MICRO_LEAD"

    lead_buckets = {}
    for name in bucket_names:
        items = [item for item in joined if bucket_name(item) == name]
        micro_group = [item["micro"] for item in items if item["micro"] is not None]
        paired_group = [
            {
                **copy.deepcopy(item["micro"]),
                "v02Outcome": copy.deepcopy(item["v02Outcome"]),
            }
            for item in items if item["micro"] is not None and item["v02"] is not None
        ]
        v02_group = [
            {"v02Outcome": copy.deepcopy(item["v02Outcome"])}
            for item in items if item["v02"] is not None
        ]
        lead_buckets[name] = {
            "episodeCount": len(items),
            "leadTimeVs15mMinutes": _stats(
                item["leadTimeVs15mMinutes"] for item in items
                if item["leadTimeVs15mMinutes"] is not None
            ),
            "shortEntryImprovementPct": _stats(
                item["shortEntryImprovementPct"] for item in items
                if item["shortEntryImprovementPct"] is not None
            ),
            "outcomesByHorizon": {
                f"{minutes}m": {
                    "micro": _leg_horizon_summary(micro_group, "microOutcome", minutes),
                    "v02": _leg_horizon_summary(v02_group, "v02Outcome", minutes),
                    "pairedSameCohort": _paired_horizon_summary(paired_group, minutes),
                } for minutes in SHORT_OUTCOME_HORIZONS_MINUTES
            },
        }

    episode_rows = [_episode_row(item) for item in joined]
    lifecycle_ids = {row["lifecycleId"] for row in episode_rows}
    symbols = {row["symbol"] for row in episode_rows}
    trading_days = {
        datetime.fromtimestamp(
            int(row["microSignalTimeMs"] or row["v02SignalTimeMs"]) / 1000,
            timezone.utc,
        ).date().isoformat()
        for row in episode_rows
    }
    stall_lifecycles = {str(item["lifecycleId"]) for item in v02_stall_episodes}
    paired_count = len(paired_joined)
    v02_count = len(effective_v02_events)
    return {
        "schemaVersion": MICRO_COMPARISON_SCHEMA_VERSION,
        "engineVersion": MICRO_COMPARISON_ENGINE_VERSION,
        "reportType": "MICRO_5M_VS_15M_V02_VALIDATION",
        "comparisonBasis": COMPARISON_BASIS_5M,
        "sourceArtifact": MICRO_REVERSAL_SIGNALS_FILENAME,
        "sourceArtifactSha256": source_sha256,
        "v02SourceArtifact": V02_PATH_FILENAME,
        "v02SourceArtifactSha256": v02_source_sha256,
        "v02OutcomeSourceArtifact": V02_REVERSAL_5M_OUTCOMES_FILENAME,
        "v02OutcomeSourceArtifactSha256": v02_outcome_source_sha256,
        "coverage": {
            "microSignalCount": len(ordered), "v02SignalCount": v02_count,
            "pairedCount": paired_count, "paired15mCount": paired_count,
            "microOnlyCount": len(ordered) - paired_count,
            "v02OnlyCount": v02_count - paired_count,
            "unpairedMicroOnlyCount": len(ordered) - paired_count,
            "microCoverageOfV02": _rate(paired_count, v02_count),
            "v02CoverageOfMicro": _rate(paired_count, len(ordered)),
            "pairingRate": _rate(paired_count, len(ordered)),
            "uniqueLifecycleCount": len(lifecycle_ids),
            "uniqueSymbolCount": len(symbols),
            "uniqueTradingDayCount": len(trading_days),
            "v02StallEpisodeCount": len(v02_stall_episodes),
            "v02StallLifecycleCount": len(stall_lifecycles),
            "classificationCounts": {
                name: sum(item["pairingClassification"] == name for item in joined)
                for name in classifications
            },
        },
        "timingAndEntry": {
            "leadTimeVs15mMinutes": _stats(
                item["leadTimeVs15mMinutes"] for item in paired_joined
            ),
            "shortEntryImprovementPct": _stats(
                item["shortEntryImprovementPct"] for item in paired_joined
            ),
            "positiveShortEntryImprovementCount": positive_improvement,
            "positiveShortEntryImprovementRate": _rate(positive_improvement, paired_count),
        },
        "outcomeTimingMinutes": {
            "micro": {
                name: _stats(
                    row["microOutcome"][name] for row in ordered
                    if row["microOutcome"][name] is not None
                ) for name in timing_names
            },
            "v02": {
                name: _stats(
                    row["v02Outcome"][name] for row in v02_all
                    if row["v02Outcome"] is not None
                    and row["v02Outcome"][name] is not None
                ) for name in timing_names
            },
        },
        "outcomesByHorizon": horizons,
        "outcomeGroups": {
            "MICRO_ONLY": {
                "episodeCount": len(micro_only),
                "outcomesByHorizon": {
                    f"{minutes}m": _leg_horizon_summary(
                        micro_only, "microOutcome", minutes
                    ) for minutes in SHORT_OUTCOME_HORIZONS_MINUTES
                },
            },
            "V02_ONLY": {
                "episodeCount": v02_count - paired_count,
                "outcomesByHorizon": {
                    f"{minutes}m": _leg_horizon_summary(
                        v02_only, "v02Outcome", minutes
                    ) for minutes in SHORT_OUTCOME_HORIZONS_MINUTES
                },
            },
        },
        "leadTimeBuckets": lead_buckets,
        "episodeComparisons": episode_rows,
    }


def _csv_columns() -> list[str]:
    columns = [
        "watchId", "lifecycleId", "symbol", "episodeTimeMs", "microStallTimeMs",
        "microSignalTimeMs", "v02SignalTimeMs", "pairingClassification",
        "leadTimeVs15mMinutes", "microEntryPrice", "v02EntryPrice",
        "shortEntryImprovementPct", "v02StateAtTrigger", "comparisonBasis",
        "microOutcomeStatus", "v02OutcomeStatus",
    ]
    for suffix in ("Mfe", "1Pct", "2Pct", "3Pct"):
        columns.extend((
            f"microTimeToShort{suffix}Minutes", f"v02TimeToShort{suffix}Minutes",
        ))
    for minutes in SHORT_OUTCOME_HORIZONS_MINUTES:
        for leg in ("micro", "v02"):
            columns.extend((
                f"{leg}{minutes}mQuality", f"{leg}{minutes}mShortMfePct",
                f"{leg}{minutes}mShortMaePct",
                *(f"{leg}{minutes}mMfeAtLeast{int(t)}Pct" for t in SHORT_MFE_THRESHOLDS_PCT),
            ))
        columns.extend((
            f"delta{minutes}mShortMfePctPointsMicroMinusV02",
            f"delta{minutes}mShortMaePctPointsMicroMinusV02",
        ))
    return columns


def _csv_value(value: object) -> object:
    if value is None:
        return ""
    if type(value) is bool:
        return "true" if value else "false"
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Comparison CSV non-finite numeric içeremez.")
    return value


def build_micro_reversal_comparison_csv(
    rows: Sequence[Mapping], *, v02_events: Sequence[Mapping] | None = None,
    v02_outcome_rows: Sequence[Mapping] = (),
) -> bytes:
    columns = _csv_columns()
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    effective_v02_events = (
        _fallback_v02_events(rows, v02_outcome_rows)
        if v02_events is None else v02_events
    )
    for source in _full_outer_join(rows, effective_v02_events, v02_outcome_rows):
        episode = _episode_row(source)
        flat = {name: episode.get(name) for name in columns}
        for minutes in SHORT_OUTCOME_HORIZONS_MINUTES:
            value = episode["horizons"][f"{minutes}m"]
            for leg in ("micro", "v02"):
                horizon = value[leg]
                flat[f"{leg}{minutes}mQuality"] = None if horizon is None else horizon["quality"]
                flat[f"{leg}{minutes}mShortMfePct"] = None if horizon is None else horizon["shortMfePct"]
                flat[f"{leg}{minutes}mShortMaePct"] = None if horizon is None else horizon["shortMaePct"]
                for threshold in SHORT_MFE_THRESHOLDS_PCT:
                    flat[f"{leg}{minutes}mMfeAtLeast{int(threshold)}Pct"] = (
                        None if horizon is None else horizon[f"mfeAtLeast{int(threshold)}Pct"]
                    )
            flat[f"delta{minutes}mShortMfePctPointsMicroMinusV02"] = value["shortMfeDeltaPctPointsMicroMinusV02"]
            flat[f"delta{minutes}mShortMaePctPointsMicroMinusV02"] = value["shortMaeDeltaPctPointsMicroMinusV02"]
        writer.writerow({name: _csv_value(flat.get(name)) for name in columns})
    return output.getvalue().encode("utf-8")


def write_micro_reversal_comparison(run_dir: str | Path) -> dict[str, object]:
    root = Path(run_dir)
    source = root / MICRO_REVERSAL_SIGNALS_FILENAME
    store = MicroReversalSignalStore(source)
    source_sha = logical_artifact_sha256(source) if artifact_exists(source) else None
    v02_path = root / V02_PATH_FILENAME
    if artifact_exists(v02_path):
        v02_events, stall_episodes, v02_source_sha = read_v02_comparison_source(v02_path)
    else:
        v02_events, stall_episodes, v02_source_sha = None, (), None
    v02_outcome_path = root / V02_REVERSAL_5M_OUTCOMES_FILENAME
    v02_outcome_store = V02Reversal5mOutcomeStore(v02_outcome_path)
    v02_outcome_rows = v02_outcome_store.rows()
    v02_outcome_source_sha = (
        logical_artifact_sha256(v02_outcome_path)
        if artifact_exists(v02_outcome_path) else None
    )
    report = build_micro_reversal_comparison(
        store.rows(), source_sha256=source_sha, v02_events=v02_events,
        v02_outcome_rows=v02_outcome_rows,
        v02_source_sha256=v02_source_sha,
        v02_outcome_source_sha256=v02_outcome_source_sha,
        v02_stall_episodes=stall_episodes,
    )
    json_payload = (
        json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        + "\n"
    ).encode("utf-8")
    _atomic_write(root / MICRO_COMPARISON_JSON_FILENAME, json_payload)
    _atomic_write(
        root / MICRO_COMPARISON_CSV_FILENAME,
        build_micro_reversal_comparison_csv(
            store.rows(), v02_events=v02_events,
            v02_outcome_rows=v02_outcome_rows,
        ),
    )
    return report
