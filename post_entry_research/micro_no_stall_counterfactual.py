"""Analysis-only counterfactual: remove only the micro-STALLED trigger gate.

The frozen thresholds, DECELERATION activation, closed-5m price basis and
persisted observation boundary remain unchanged.  No signal/store/state is
mutated and no unobserved candle is inferred.
"""
from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path

from artifact_catalog import artifact_exists
from statistics import fmean, median

from .micro_fast_giveback import (
    MICRO_FAST_GIVEBACK_FRACTION,
    MICRO_FAST_GIVEBACK_PCT_POINTS,
    MICRO_LAGS_15M,
    MICRO_LEADS_15M,
    MICRO_ONLY,
    MICRO_REVERSAL_SIGNALS_FILENAME,
    MICRO_SAME_TIME_15M,
    MicroReversalSignalStore,
)
from .micro_reversal import (
    MICRO_REVERSAL_5M_PATH_FILENAME,
    MICRO_REVERSAL_WATCH_STATE_FILENAME,
    MINUTE_MS,
    MicroReversal5mArtifactStore,
    MicroReversalWatchStateStore,
)
from .v02_outcomes import (
    V02_REVERSAL_5M_OUTCOMES_FILENAME,
    V02Reversal5mOutcomeStore,
)
from .reversal_5m_research import (
    REVERSAL_5M_RESEARCH_PATH_FILENAME,
    Reversal5mResearchPathStore,
    build_short_outcome_from_research_path,
)


NO_STALL_COUNTERFACTUAL_JSON_FILENAME = "micro_no_stall_counterfactual.json"
NO_STALL_COUNTERFACTUAL_CSV_FILENAME = "micro_no_stall_counterfactual.csv"
NO_STALL_COUNTERFACTUAL_SCHEMA_VERSION = "1.0"
NO_STALL_COUNTERFACTUAL_ENGINE_VERSION = "1.1-raw-ohlc-outcomes"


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


def _stats(values: list[int | float]) -> dict[str, int | float | None]:
    if not values:
        return {"count": 0, "mean": None, "median": None, "min": None, "max": None}
    return {
        "count": len(values), "mean": fmean(values), "median": median(values),
        "min": min(values), "max": max(values),
    }


def _classification(counterfactual_time: int | None, v02_time: int | None) -> tuple[str | None, int | None]:
    if counterfactual_time is None:
        return None, None
    if v02_time is None:
        return MICRO_ONLY, None
    lead = (v02_time - counterfactual_time) // MINUTE_MS
    return (
        MICRO_SAME_TIME_15M if lead == 0
        else MICRO_LEADS_15M if lead > 0 else MICRO_LAGS_15M,
        lead,
    )


def qualifies_front_run_no_stall(row: dict) -> bool:
    giveback = row.get("givebackPctPoints")
    fraction = row.get("givebackFraction")
    return (
        giveback is not None
        and fraction is not None
        and float(giveback) >= MICRO_FAST_GIVEBACK_PCT_POINTS
        and float(fraction) >= MICRO_FAST_GIVEBACK_FRACTION
    )


def _qualifies_no_stall(row: dict) -> bool:
    """Backward-compatible alias; canonical Q10 name is FRONT_RUN no-stall."""
    return qualifies_front_run_no_stall(row)


def build_no_stall_counterfactual(run_dir: str | Path) -> dict[str, object]:
    root = Path(run_dir)
    repository = MicroReversalWatchStateStore(
        root / MICRO_REVERSAL_WATCH_STATE_FILENAME
    ).load()
    path_rows = MicroReversal5mArtifactStore(
        root / MICRO_REVERSAL_5M_PATH_FILENAME
    ).rows()
    signals = {
        row["watchId"]: row for row in MicroReversalSignalStore(
            root / MICRO_REVERSAL_SIGNALS_FILENAME
        ).rows()
    }
    v02_rows = {
        row["watchId"]: row for row in V02Reversal5mOutcomeStore(
            root / V02_REVERSAL_5M_OUTCOMES_FILENAME
        ).rows()
    }
    research_path = root / REVERSAL_5M_RESEARCH_PATH_FILENAME
    research_rows = (
        Reversal5mResearchPathStore(research_path).rows()
        if artifact_exists(research_path) else ()
    )
    research_paths: dict[str, list[dict]] = {}
    for row in research_rows:
        research_paths.setdefault(str(row["watchId"]), []).append(row)
    paths: dict[str, list[dict]] = {}
    for row in path_rows:
        paths.setdefault(str(row["watchId"]), []).append(row)
    for rows in paths.values():
        rows.sort(key=lambda row: int(row["analysisTimeMs"]))

    episodes = []
    advances = []
    counterfactual_leads = []
    classifications: dict[str, int] = {}
    for state in repository.all():
        watch_id = state.watch_id
        observed = paths.get(watch_id, [])
        candidate = next((
            row for row in observed
            if qualifies_front_run_no_stall(row)
        ), None)
        actual = signals.get(watch_id)
        v02 = v02_rows.get(watch_id)
        candidate_time = None if candidate is None else int(candidate["analysisTimeMs"])
        actual_time = None if actual is None else int(actual["microSignalTimeMs"])
        v02_time = None if v02 is None else int(v02["v02SignalTimeMs"])
        classification, lead = _classification(candidate_time, v02_time)
        counterfactual_outcome = (
            None if candidate is None or watch_id not in research_paths else
            build_short_outcome_from_research_path(
                research_paths[watch_id], watch_id=watch_id,
                entry_time_ms=candidate_time,
                entry_price=float(candidate["currentPrice"]),
            )
        )
        if classification is not None:
            classifications[classification] = classifications.get(classification, 0) + 1
        if lead is not None:
            counterfactual_leads.append(lead)
        advancement = (
            None if candidate_time is None or actual_time is None
            else (actual_time - candidate_time) // MINUTE_MS
        )
        if advancement is not None:
            advances.append(advancement)
        episode_row = {
            "watchId": watch_id,
            "lifecycleId": state.lifecycle_id,
            "symbol": state.symbol,
            "episodeTimeMs": state.episode_time_ms,
            "originalWatchStatus": state.status,
            "observed5mRowCount": len(observed),
            "firstObserved5mTimeMs": None if not observed else observed[0]["analysisTimeMs"],
            "lastObserved5mTimeMs": None if not observed else observed[-1]["analysisTimeMs"],
            "counterfactualStatus": (
                "NO_PATH" if not observed else
                "TRIGGERED" if candidate is not None else
                "NO_TRIGGER_IN_OBSERVED_PATH"
            ),
            "counterfactualSignalTimeMs": candidate_time,
            "counterfactualMinutesAfterActivation": (
                None if candidate_time is None
                else (candidate_time - state.episode_time_ms) // MINUTE_MS
            ),
            "counterfactualEntryPrice": (
                None if candidate is None else candidate["currentPrice"]
            ),
            "givebackPctPoints": (
                None if candidate is None else candidate["givebackPctPoints"]
            ),
            "givebackFraction": (
                None if candidate is None else candidate["givebackFraction"]
            ),
            "microStalledAtCandidate": (
                None if candidate is None else candidate["microStalled"]
            ),
            "microStallTimeMsAtCandidate": (
                None if candidate is None else candidate["microStallTimeMs"]
            ),
            "actualMicroSignalTimeMs": actual_time,
            "actualMicroEntryPrice": (
                None if actual is None else actual["microEntryPrice"]
            ),
            "entryAdvanceVsActualMicroMinutes": advancement,
            "v02SignalTimeMs": v02_time,
            "v02EntryPrice": None if v02 is None else v02["v02EntryPrice"],
            "counterfactualLeadVs15mMinutes": lead,
            "counterfactualClassification": classification,
            "counterfactualOutcomeStatus": (
                None if counterfactual_outcome is None
                else counterfactual_outcome["status"]
            ),
            "counterfactualTimeToShortMfeMinutes": (
                None if counterfactual_outcome is None
                else counterfactual_outcome["timeToShortMfeMinutes"]
            ),
            "counterfactualTimeToShort1PctMinutes": (
                None if counterfactual_outcome is None
                else counterfactual_outcome["timeToShort1PctMinutes"]
            ),
            "counterfactualTimeToShort2PctMinutes": (
                None if counterfactual_outcome is None
                else counterfactual_outcome["timeToShort2PctMinutes"]
            ),
            "counterfactualTimeToShort3PctMinutes": (
                None if counterfactual_outcome is None
                else counterfactual_outcome["timeToShort3PctMinutes"]
            ),
            "comparisonBasis": "PERSISTED_CLOSED_5M_PATH",
            "outcomeBasis": (
                "RAW_CLOSED_5M_OHLC" if counterfactual_outcome is not None else None
            ),
        }
        for minutes in (15, 30, 60, 120):
            horizon = (
                None if counterfactual_outcome is None
                else counterfactual_outcome["horizons"][f"{minutes}m"]
            )
            prefix = f"counterfactual{minutes}m"
            episode_row[f"{prefix}Quality"] = None if horizon is None else horizon["quality"]
            episode_row[f"{prefix}ShortMfePct"] = None if horizon is None else horizon["shortMfePct"]
            episode_row[f"{prefix}ShortMaePct"] = None if horizon is None else horizon["shortMaePct"]
            for threshold in (1, 2, 3, 5):
                episode_row[f"{prefix}MfeAtLeast{threshold}Pct"] = (
                    None if horizon is None else horizon[f"mfeAtLeast{threshold}Pct"]
                )
        episodes.append(episode_row)

    trigger_count = sum(row["counterfactualStatus"] == "TRIGGERED" for row in episodes)
    actual_count = len(signals)
    return {
        "schemaVersion": NO_STALL_COUNTERFACTUAL_SCHEMA_VERSION,
        "engineVersion": NO_STALL_COUNTERFACTUAL_ENGINE_VERSION,
        "analysisType": "REMOVE_MICRO_STALLED_GATE_ONLY",
        "retainedRules": {
            "activation": "15M_DECELERATION_EPISODE",
            "givebackPctPointsMin": MICRO_FAST_GIVEBACK_PCT_POINTS,
            "givebackFractionMin": MICRO_FAST_GIVEBACK_FRACTION,
            "entryPrice": "FIRST_QUALIFYING_CLOSED_5M_CLOSE",
        },
        "dataBasis": {
            "sourceArtifact": MICRO_REVERSAL_5M_PATH_FILENAME,
            "raw5mCacheAvailable": bool(research_rows),
            "rawOutcomeSourceArtifact": (
                REVERSAL_5M_RESEARCH_PATH_FILENAME if research_rows else None
            ),
            "raw5mResearchRowCount": len(research_rows),
            "extendsBeyondPersistedPath": bool(research_rows),
        },
        "coverage": {
            "watchEpisodeCount": len(episodes),
            "episodeWithPathCount": sum(bool(paths.get(row["watchId"])) for row in episodes),
            "persisted5mRowCount": len(path_rows),
            "actualMicroSignalCount": actual_count,
            "counterfactualTriggerCount": trigger_count,
            "counterfactualOutcomeCompleteCount": sum(
                row["counterfactualOutcomeStatus"] == "COMPLETE" for row in episodes
            ),
            "newCounterfactualTriggerCount": sum(
                row["counterfactualStatus"] == "TRIGGERED"
                and row["actualMicroSignalTimeMs"] is None for row in episodes
            ),
            "noTriggerInObservedPathCount": sum(
                row["counterfactualStatus"] == "NO_TRIGGER_IN_OBSERVED_PATH"
                for row in episodes
            ),
            "noPathCount": sum(row["counterfactualStatus"] == "NO_PATH" for row in episodes),
            "classificationCounts": classifications,
        },
        "timing": {
            "entryAdvanceVsActualMicroMinutes": _stats(advances),
            "counterfactualLeadVs15mMinutes": _stats(counterfactual_leads),
            "earlierThanActualMicroCount": sum(value > 0 for value in advances),
            "sameAsActualMicroCount": sum(value == 0 for value in advances),
        },
        "counterfactualOutcomesByHorizon": {
            f"{minutes}m": {
                "completeCount": sum(
                    row[f"counterfactual{minutes}mQuality"] == "COMPLETE"
                    for row in episodes
                ),
                "shortMfePct": _stats([
                    row[f"counterfactual{minutes}mShortMfePct"] for row in episodes
                    if row[f"counterfactual{minutes}mQuality"] == "COMPLETE"
                ]),
                "shortMaePct": _stats([
                    row[f"counterfactual{minutes}mShortMaePct"] for row in episodes
                    if row[f"counterfactual{minutes}mQuality"] == "COMPLETE"
                ]),
                "thresholds": {
                    f"mfeAtLeast{threshold}Pct": {
                        "hitCount": sum(
                            row[f"counterfactual{minutes}mMfeAtLeast{threshold}Pct"] is True
                            for row in episodes
                        ),
                        "eligibleCount": sum(
                            row[f"counterfactual{minutes}mQuality"] == "COMPLETE"
                            for row in episodes
                        ),
                    } for threshold in (1, 2, 3, 5)
                },
            } for minutes in (15, 30, 60, 120)
        },
        "episodes": episodes,
    }


def _csv_payload(report: dict[str, object]) -> bytes:
    rows = report["episodes"]
    columns = list(rows[0]) if rows else ["watchId"]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def write_no_stall_counterfactual(run_dir: str | Path) -> dict[str, object]:
    root = Path(run_dir)
    report = build_no_stall_counterfactual(root)
    _atomic_write(
        root / NO_STALL_COUNTERFACTUAL_JSON_FILENAME,
        (json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8"),
    )
    _atomic_write(root / NO_STALL_COUNTERFACTUAL_CSV_FILENAME, _csv_payload(report))
    return report
