"""Canonical Q09 V1-triggered 1m causal burst.

The burst is event-scoped: exact Stage5 V1 first touch T* -> T*+1..T*+15.
It is causal X only and never fills Phase3 full-horizon 1m outcomes.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from artifact_catalog import artifact_exists, logical_artifact_sha256
from market_breadth import (
    CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION,
    latest_market_context_at_or_before,
    validate_canonical_market_context_rows,
)
from post_entry_research.artifacts import _JsonlIdentityStore
from post_entry_research.derived import load_and_validate_stage5_outputs
from post_entry_research.derived_artifacts import DERIVED_PATH_FILENAME, write_json_atomic
from post_entry_research.micro_reversal import normalize_closed_binance_futures_kline
from post_entry_research.running_state import (
    advance_running_state,
    mark_running_state_gap,
    running_recovery_metrics,
)
from post_entry_research.state_store import PostEntryTrackerStateStore
from post_entry_research.universal_5m import (
    EXACT_PATH_EXTREMA,
    OBSERVED_PATH_EXTREMA_WITH_GAPS,
    UNIVERSAL_5M_PATH_RELATIVE,
    load_and_validate_universal_5m_outputs,
)
from .v1_state import (
    V1_STATE_ID, V1_STATE_SPEC_HASH, V1_STATE_VERSION,
    V1_TRIGGER_FILENAME, load_and_validate_v1_trigger_outputs,
)

MINUTE_MS = 60_000
V1_MICRO_INTERVAL_MINUTES = 1
V1_MICRO_BURST_DURATION_MINUTES = 15
V1_MICRO_EXPECTED_ROWS_PER_BURST = 15
V1_MICRO_SCHEMA_VERSION = "1.0"
V1_MICRO_ENGINE_VERSION = "1.0-v1-triggered-causal"
V1_MICRO_PATH_RELATIVE = Path("micro_1m") / "v1_micro_1m_path.jsonl"
V1_MICRO_SUMMARY_RELATIVE = Path("micro_1m") / "v1_micro_1m_summary.json"

QUALITY_COMPLETE = "COMPLETE"
QUALITY_PARTIAL = "PARTIAL"
QUALITY_UNAVAILABLE = "UNAVAILABLE"
QUALITY_VALUES = frozenset({QUALITY_COMPLETE, QUALITY_PARTIAL, QUALITY_UNAVAILABLE})

Micro1mProvider = Callable[[str, int, int, int], Sequence[Mapping | Sequence]]


class V1MicroBurstError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Closed1mCandle:
    open_time_ms: int
    raw_close_time_ms: int
    close_boundary_ms: int
    open: float | None
    high: float
    low: float | None
    close: float
    volume: float | None
    quote_volume: float | None
    trade_count: int | None
    taker_buy_base_volume: float | None
    taker_buy_quote_volume: float | None

    @classmethod
    def from_raw(cls, raw: Mapping | Sequence) -> "Closed1mCandle":
        value = normalize_closed_binance_futures_kline(raw, interval_minutes=1)
        return cls(
            int(value["openTimeMs"]), int(value["rawCloseTimeMs"]), int(value["closeBoundaryMs"]),
            value["open"], float(value["high"]), value["low"], float(value["close"]),
            value["volume"], value["quoteVolume"], value["tradeCount"],
            value["takerBuyBaseVolume"], value["takerBuyQuoteVolume"],
        )


class V1Micro1mArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path, key_field="microSnapshotId", validator=validate_v1_micro_row)


def _finite(value: object, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise V1MicroBurstError(f"{name} numeric olmalıdır.")
    number = float(value)
    if not math.isfinite(number) or (positive and number <= 0):
        raise V1MicroBurstError(f"{name} finite{' ve >0' if positive else ''} olmalıdır.")
    return number


def _optional_finite(value: object, name: str) -> float | None:
    return None if value is None else _finite(value, name)


def _nonempty(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise V1MicroBurstError(f"{name} non-empty str olmalıdır.")
    return value


def _micro_snapshot_id(dataset_id: str, lifecycle_id: str, decision_id: str, analysis_time_ms: int) -> str:
    return hashlib.sha256(f"{dataset_id}|{lifecycle_id}|{decision_id}|{analysis_time_ms}".encode("utf-8")).hexdigest()


def _schedule(t_star: int) -> tuple[int, ...]:
    if isinstance(t_star, bool) or not isinstance(t_star, int) or t_star < 0:
        raise V1MicroBurstError("T* non-negative int olmalıdır.")
    return tuple(t_star + minute * MINUTE_MS for minute in range(1, V1_MICRO_BURST_DURATION_MINUTES + 1))


def _normalize_source(raw_rows: Sequence[Mapping | Sequence], *, t_star: int, as_of_time_ms: int) -> dict[int, Closed1mCandle]:
    source: dict[int, Closed1mCandle] = {}
    required_end = t_star + V1_MICRO_BURST_DURATION_MINUTES * MINUTE_MS
    for raw in raw_rows:
        candle = Closed1mCandle.from_raw(raw)
        if not (t_star <= candle.open_time_ms < required_end):
            continue
        if candle.close_boundary_ms > as_of_time_ms:
            continue
        boundary = candle.close_boundary_ms
        if boundary in source:
            raise V1MicroBurstError(f"Duplicate 1m closeBoundaryMs: {boundary}")
        source[boundary] = candle
    return source


def _candle_projection(candle: Closed1mCandle) -> dict[str, object]:
    return {
        "openTimeMs": candle.open_time_ms,
        "rawCloseTimeMs": candle.raw_close_time_ms,
        "closeBoundaryMs": candle.close_boundary_ms,
        "open": candle.open,
        "high": candle.high,
        "low": candle.low,
        "close": candle.close,
        "volume": candle.volume,
        "quoteVolume": candle.quote_volume,
        "tradeCount": candle.trade_count,
        "takerBuyBaseVolume": candle.taker_buy_base_volume,
        "takerBuyQuoteVolume": candle.taker_buy_quote_volume,
        "source": "BINANCE_FUTURES_KLINE_1M",
    }


def _running_projection(state: Mapping, current_return: float | None) -> dict[str, object]:
    recovery = running_recovery_metrics(state, current_return)
    complete = state.get("runningStateHistoryComplete") is True
    return {
        "runningStateHistoryComplete": complete,
        "extremaSemantics": EXACT_PATH_EXTREMA if complete else OBSERVED_PATH_EXTREMA_WITH_GAPS,
        "runningMfePct": state.get("runningMfePct"),
        "runningMaePct": state.get("runningMaePct"),
        "runningPeakPrice": state.get("runningPeakPrice"),
        "runningPeakObservedAtMs": state.get("runningPeakObservedAtMs"),
        "runningTroughPrice": state.get("runningTroughPrice"),
        "runningTroughObservedAtMs": state.get("runningTroughObservedAtMs"),
        "givebackFromPeakPctPoints": state.get("givebackFromPeakPctPoints"),
        "givebackRatio": state.get("givebackRatio"),
        "recoveryFromTroughPctPoints": recovery["recoveryFromRunningTroughPctPoints"],
        "recoveryRatio": recovery["recoveryRatio"],
        "minutesSincePeak": None if state.get("runningPeakObservedAtMs") is None else None,
        "minutesSinceTrough": None if state.get("runningTroughObservedAtMs") is None else None,
        "newRunningHighThisBar": state.get("newRunningHighThisBar"),
        "newRunningLowThisBar": state.get("newRunningLowThisBar"),
    }


def _fill_running_minutes(projection: dict[str, object], *, analysis_time_ms: int) -> None:
    peak = projection.get("runningPeakObservedAtMs")
    trough = projection.get("runningTroughObservedAtMs")
    projection["minutesSincePeak"] = None if peak is None else (analysis_time_ms - int(peak)) // MINUTE_MS
    projection["minutesSinceTrough"] = None if trough is None else (analysis_time_ms - int(trough)) // MINUTE_MS
    if projection["minutesSincePeak"] is not None and projection["minutesSincePeak"] < 0:
        raise V1MicroBurstError("running peak future olamaz.")
    if projection["minutesSinceTrough"] is not None and projection["minutesSinceTrough"] < 0:
        raise V1MicroBurstError("running trough future olamaz.")


def _taker_share(candle: Closed1mCandle | None) -> float | None:
    if candle is None or candle.quote_volume is None or candle.taker_buy_quote_volume is None or candle.quote_volume <= 0:
        return None
    return 100.0 * candle.taker_buy_quote_volume / candle.quote_volume


def _signed_flow(candle: Closed1mCandle | None) -> float | None:
    if candle is None or candle.quote_volume is None or candle.taker_buy_quote_volume is None:
        return None
    return 2.0 * candle.taker_buy_quote_volume - candle.quote_volume


def _return(price_now: float | None, price_then: float | None) -> float | None:
    if price_now is None or price_then is None or price_then <= 0:
        return None
    return (price_now / price_then - 1.0) * 100.0


def _latest_row(rows: Sequence[Mapping], cutoff_ms: int) -> Mapping | None:
    eligible = [row for row in rows if int(row["analysisTimeMs"]) <= cutoff_ms]
    return max(eligible, key=lambda row: int(row["analysisTimeMs"])) if eligible else None


def _group(rows: Sequence[Mapping]) -> dict[str, list[Mapping]]:
    grouped: dict[str, list[Mapping]] = defaultdict(list)
    for row in rows:
        grouped[str(row["lifecycleId"])].append(row)
    for values in grouped.values():
        values.sort(key=lambda item: int(item["analysisTimeMs"]))
    return dict(grouped)


def _load_market_context_dependency(root: Path, dataset_id: str) -> tuple[list[dict], dict]:
    context_path = root / "research_market_context" / "market_context_summary.jsonl"
    manifest_path = root / "research_market_context" / "manifest.json"
    if not context_path.exists() or not manifest_path.exists():
        raise V1MicroBurstError("PHASE4_MARKET_CONTEXT_DEPENDENCY_MISSING")
    rows: list[dict] = []
    try:
        for line in context_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise TypeError("market context row dict olmalıdır.")
                rows.append(value)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError) as error:
        raise V1MicroBurstError(f"PHASE4_MARKET_CONTEXT_DEPENDENCY_INVALID: {error}") from error
    validate_canonical_market_context_rows(rows, require_dataset_id=True)
    if not rows or {row["datasetId"] for row in rows} != {dataset_id}:
        raise V1MicroBurstError("PHASE4_MARKET_CONTEXT_DATASET_MISMATCH")
    if not isinstance(manifest, Mapping) or manifest.get("canonicalMarketContextSchemaVersion") != CANONICAL_MARKET_CONTEXT_SCHEMA_VERSION:
        raise V1MicroBurstError("PHASE4_MARKET_CONTEXT_MANIFEST_INVALID")
    if manifest.get("status") not in {"COMPLETE", "PARTIAL"}:
        raise V1MicroBurstError("PHASE4_MARKET_CONTEXT_NOT_MATERIALIZED")
    expected_sha = logical_artifact_sha256(context_path)
    if manifest.get("marketContextSummarySha256") != expected_sha:
        raise V1MicroBurstError("PHASE4_MARKET_CONTEXT_SHA_MISMATCH")
    return rows, dict(manifest)


def _micro_running_seed(universal_t_star: Mapping, stage5_t_star: Mapping) -> dict[str, object]:
    ustate = universal_t_star.get("runningState")
    sstate = stage5_t_star.get("runningState")
    if not isinstance(ustate, Mapping) or not isinstance(sstate, Mapping):
        raise V1MicroBurstError("T* running state source missing.")
    if ustate.get("runningStateHistoryComplete") is True and sstate.get("runningStateHistoryComplete") is True:
        for field in ("runningMfePct", "runningMaePct", "runningPeakPrice", "runningTroughPrice"):
            if not math.isclose(_finite(ustate.get(field), field), _finite(sstate.get(field), field), rel_tol=0.0, abs_tol=1e-9):
                raise V1MicroBurstError(f"T* Stage5/Universal running-state parity mismatch: {field}")
    seed = copy.deepcopy(dict(ustate))
    # Cadence-neutral bridge: barsSince* are 5m counters and must not be carried
    # as if they were 1m counters. advance_running_state recalculates internally;
    # persisted micro projection omits them entirely.
    return seed


def _assert_1m_5m_integrity(*, t_star: int, micro_candles: Mapping[int, Closed1mCandle], universal_rows: Sequence[Mapping]) -> None:
    by_time = {int(row["analysisTimeMs"]): row for row in universal_rows}
    for minutes in (5, 10, 15):
        boundary = t_star + minutes * MINUTE_MS
        block = [micro_candles.get(boundary - offset * MINUTE_MS) for offset in range(4, -1, -1)]
        if any(candle is None for candle in block):
            continue
        if any(candle.open is None or candle.low is None for candle in block):
            continue
        urow = by_time.get(boundary)
        ubar = urow.get("closed5mBar") if isinstance(urow, Mapping) else None
        if not isinstance(ubar, Mapping):
            continue
        first, last = block[0], block[-1]
        comparisons = (
            (first.open, ubar.get("open"), "open"),
            (last.close, ubar.get("close"), "close"),
            (max(c.high for c in block), ubar.get("high"), "high"),
            (min(c.low for c in block if c.low is not None), ubar.get("low"), "low"),
        )
        for left, right, field in comparisons:
            if left is None or right is None or not math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-12):
                raise V1MicroBurstError(f"CROSS_RESOLUTION_1M_5M_OHLC_MISMATCH {boundary} {field}")


def _assert_running_boundary_parity(*, row: Mapping, universal_row: Mapping) -> None:
    if row["qualityByFamily"]["price1m"] != QUALITY_COMPLETE:
        return
    if universal_row.get("qualityByFamily", {}).get("price5m") != QUALITY_COMPLETE:
        return
    mstate = row["runningState"]
    ustate = universal_row["runningState"]
    for field in ("runningMfePct", "runningMaePct", "runningPeakPrice", "runningTroughPrice"):
        if not math.isclose(float(mstate[field]), float(ustate[field]), rel_tol=0.0, abs_tol=1e-9):
            raise V1MicroBurstError(f"CROSS_RESOLUTION_RUNNING_STATE_MISMATCH {row['analysisTimeMs']} {field}")


def _forbidden_paths(value: object, prefix: str = "$.") -> tuple[str, ...]:
    banned_prefixes = tuple(
        value.casefold()
        for value in ("future", "remaining", "final", "postTouch", "preTouch", "peakLock", "eventual")
    )
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            text = str(key)
            normalized = text.casefold()
            if any(normalized.startswith(item) for item in banned_prefixes):
                found.append(prefix + text)
            found.extend(_forbidden_paths(child, prefix + text + "."))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(_forbidden_paths(child, f"{prefix}{index}."))
    return tuple(found)

def validate_v1_micro_row(row: Mapping) -> None:
    required = {
        "schemaVersion", "engineVersion", "stateId", "stateVersion", "stateSpecHash",
        "datasetId", "lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice",
        "canonicalV1DecisionId", "v1TriggerPathSnapshotId", "v1FirstTouchAnalysisTimeMs",
        "microSnapshotId", "analysisTimeMs", "featureCutoffTimeMs", "minutesSinceV1Touch",
        "closed1mBar", "analysisPrice", "currentReturnPct", "return1mPct", "return3mPct", "return5mPct",
        "runningState", "takerBuyShare1mPct", "signedTakerFlow1mQuote",
        "cumulativeSignedTakerFlowQuoteSinceBurst", "cumulativeSignedTakerFlowQuoteSinceEntry",
        "oiValueLatest", "oiObservedAtMs", "oiAgeMinutes", "oiQuality", "oiSourceUniversal5mAnalysisTimeMs",
        "marketPhase", "marketPhaseSourceAnalysisTimeMs", "marketPhaseAgeMinutes", "marketPhaseQuality",
        "marketPhaseHistoryComplete", "marketContextRowId", "marketContextSourceAnalysisTimeMs",
        "marketContextAgeMinutes", "marketContextQuality", "qualityByFamily", "qualityReasons", "missingFeatures",
        "sourceStage5ArtifactSha256", "sourceV1TriggerArtifactSha256", "sourceUniversal5mArtifactSha256",
        "source1mProvider", "source1mInterval",
    }
    if not isinstance(row, Mapping) or set(row) != required:
        raise ValueError("V1 micro row key contract bozuk.")
    if row["schemaVersion"] != V1_MICRO_SCHEMA_VERSION or row["engineVersion"] != V1_MICRO_ENGINE_VERSION:
        raise ValueError("V1 micro version contract bozuk.")
    if row["stateId"] != V1_STATE_ID or row["stateVersion"] != V1_STATE_VERSION or row["stateSpecHash"] != V1_STATE_SPEC_HASH:
        raise ValueError("V1 micro state freeze contract bozuk.")
    if row["sourceDirection"] != "LONG":
        raise ValueError("V1 micro LONG contract bozuk.")
    if row["featureCutoffTimeMs"] != row["analysisTimeMs"]:
        raise ValueError("V1 micro feature cutoff analysisTime ile eşit olmalıdır.")
    if not 1 <= row["minutesSinceV1Touch"] <= 15:
        raise ValueError("V1 micro minutesSinceV1Touch 1..15 olmalıdır.")
    expected_analysis = row["v1FirstTouchAnalysisTimeMs"] + row["minutesSinceV1Touch"] * MINUTE_MS
    if row["analysisTimeMs"] != expected_analysis:
        raise ValueError("V1 micro exact T*+1..15 grid bozuk.")
    expected_id = _micro_snapshot_id(row["datasetId"], row["lifecycleId"], row["canonicalV1DecisionId"], row["analysisTimeMs"])
    if row["microSnapshotId"] != expected_id:
        raise ValueError("V1 microSnapshotId deterministic identity ile uyuşmuyor.")
    bar = row["closed1mBar"]
    if bar is not None:
        if bar["closeBoundaryMs"] != row["analysisTimeMs"] or bar["openTimeMs"] != row["analysisTimeMs"] - MINUTE_MS:
            raise ValueError("V1 micro closed1mBar boundary contract bozuk.")
        if bar["closeBoundaryMs"] > row["featureCutoffTimeMs"]:
            raise ValueError("V1 micro future 1m candle içeriyor.")
        if row["analysisPrice"] != bar["close"]:
            raise ValueError("V1 micro analysisPrice closed1mBar.close ile uyuşmuyor.")
        expected_return = (float(bar["close"]) / float(row["entryPrice"]) - 1.0) * 100.0
        if row["currentReturnPct"] is None or not math.isclose(float(row["currentReturnPct"]), expected_return, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError("V1 micro currentReturnPct formula bozuk.")
        quote = bar.get("quoteVolume")
        buy = bar.get("takerBuyQuoteVolume")
        expected_share = None if quote is None or buy is None or float(quote) <= 0 else 100.0 * float(buy) / float(quote)
        expected_signed = None if quote is None or buy is None else 2.0 * float(buy) - float(quote)
        if expected_share is None:
            if row["takerBuyShare1mPct"] is not None:
                raise ValueError("V1 micro taker share unavailable contract bozuk.")
        elif row["takerBuyShare1mPct"] is None or not math.isclose(float(row["takerBuyShare1mPct"]), expected_share, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError("V1 micro taker share formula bozuk.")
        if expected_signed is None:
            if row["signedTakerFlow1mQuote"] is not None:
                raise ValueError("V1 micro signed taker flow unavailable contract bozuk.")
        elif row["signedTakerFlow1mQuote"] is None or not math.isclose(float(row["signedTakerFlow1mQuote"]), expected_signed, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError("V1 micro signed taker flow formula bozuk.")
    else:
        if row["analysisPrice"] is not None or row["currentReturnPct"] is not None:
            raise ValueError("Missing 1m candle analysis price/return üretemez.")
    for source_field in ("oiObservedAtMs", "oiSourceUniversal5mAnalysisTimeMs", "marketPhaseSourceAnalysisTimeMs", "marketContextSourceAnalysisTimeMs"):
        value = row[source_field]
        if value is not None and value > row["featureCutoffTimeMs"]:
            raise ValueError(f"V1 micro future source timestamp: {source_field}")
    if "barsSinceRunningPeak" in row["runningState"] or "barsSinceRunningTrough" in row["runningState"]:
        raise ValueError("V1 micro cadence-mixed barsSince fields persist edilemez.")
    if _forbidden_paths(row):
        raise ValueError(f"V1 micro future/evaluation leakage: {_forbidden_paths(row)}")


def _project_v1_micro_rows_for_trigger(
    *,
    trigger: Mapping,
    stage5_rows: Sequence[Mapping],
    universal_rows: Sequence[Mapping],
    market_context_rows: Sequence[Mapping],
    candles: Mapping[int, Closed1mCandle],
    source_stage5_sha: str,
    source_trigger_sha: str,
    source_universal_sha: str,
) -> list[dict]:
    """Pure deterministic Phase4 projection for one authoritative V1 trigger.

    Producer and durable loader both call this exact primitive.  The only raw
    1m input is the supplied normalized closed-candle map; this function never
    performs network I/O.
    """
    lifecycle_id = str(trigger["lifecycleId"])
    t_star = int(trigger["v1FirstTouchAnalysisTimeMs"])
    srows = sorted(stage5_rows, key=lambda row: int(row["analysisTimeMs"]))
    urows = sorted(universal_rows, key=lambda row: int(row["analysisTimeMs"]))
    stage5_t = next((row for row in srows if row["analysisTimeMs"] == t_star), None)
    universal_t = next((row for row in urows if row["analysisTimeMs"] == t_star), None)
    if stage5_t is None or universal_t is None:
        raise V1MicroBurstError("V1 trigger T* Stage5/Universal anchor missing.")
    for field in ("symbol", "sourceDirection", "entryTimeMs", "entryPrice"):
        a, b, c = trigger[field], stage5_t[field], universal_t[field]
        equal = float(a) == float(b) == float(c) if field == "entryPrice" else a == b == c
        if not equal:
            raise V1MicroBurstError(f"V1 micro anchor mismatch: {field}")

    running_state = _micro_running_seed(universal_t, stage5_t)
    anchor_price = universal_t.get("analysisPrice")
    if anchor_price is None:
        raise V1MicroBurstError("V1 micro T* Universal analysisPrice required.")
    anchor_price = _finite(anchor_price, "T* analysisPrice", positive=True)
    prices: dict[int, float] = {t_star: anchor_price}
    cumulative_burst: float | None = 0.0
    cumulative_entry = universal_t.get("cumulativeSignedTakerFlowQuoteSinceEntry")
    cumulative_entry = None if cumulative_entry is None else _finite(cumulative_entry, "cumulative flow seed")
    flow_history_complete = cumulative_entry is not None
    projected: list[dict] = []

    for ordinal, analysis_time in enumerate(_schedule(t_star), 1):
        candle = candles.get(analysis_time)
        analysis_price = None if candle is None else candle.close
        current_return = None if analysis_price is None else (analysis_price / float(trigger["entryPrice"]) - 1.0) * 100.0
        if candle is None or candle.low is None:
            running_state = mark_running_state_gap(running_state, analysis_time_ms=analysis_time, interval_minutes=1)
            running_quality = QUALITY_PARTIAL
        else:
            running_state, derived_return, quality = advance_running_state(
                running_state,
                entry_time_ms=int(trigger["entryTimeMs"]), entry_price=float(trigger["entryPrice"]),
                analysis_time_ms=analysis_time, analysis_price=candle.close,
                latest_closed_15m_bar={
                    "openTimeMs": candle.open_time_ms, "closeTimeMs": candle.close_boundary_ms,
                    "high": candle.high, "low": candle.low,
                },
                interval_minutes=1,
            )
            if current_return is None or not math.isclose(current_return, derived_return, rel_tol=0.0, abs_tol=1e-9):
                raise V1MicroBurstError("V1 micro running currentReturn parity mismatch.")
            running_quality = QUALITY_COMPLETE if quality == QUALITY_COMPLETE and running_state.get("runningStateHistoryComplete") is True else QUALITY_PARTIAL
        running_projection = _running_projection(running_state, current_return)
        _fill_running_minutes(running_projection, analysis_time_ms=analysis_time)
        if analysis_price is not None:
            prices[analysis_time] = analysis_price
        ret1 = _return(analysis_price, prices.get(analysis_time - MINUTE_MS))
        ret3 = _return(analysis_price, prices.get(analysis_time - 3 * MINUTE_MS))
        ret5 = _return(analysis_price, prices.get(analysis_time - 5 * MINUTE_MS))
        share = _taker_share(candle)
        signed = _signed_flow(candle)
        if cumulative_burst is not None and signed is not None:
            cumulative_burst += signed
        else:
            cumulative_burst = None
        if flow_history_complete and cumulative_entry is not None and signed is not None:
            cumulative_entry += signed
        else:
            cumulative_entry = None
            flow_history_complete = False

        u_source = _latest_row(urows, analysis_time)
        u_context = u_source.get("latestKnown15mContext") if isinstance(u_source, Mapping) else None
        oi_value = u_context.get("openInterestValueLatest") if isinstance(u_context, Mapping) else None
        oi_observed = u_context.get("openInterestLatestTimestamp") if isinstance(u_context, Mapping) else None
        oi_quality = u_source.get("qualityByFamily", {}).get("oi", QUALITY_UNAVAILABLE) if isinstance(u_source, Mapping) else QUALITY_UNAVAILABLE
        if oi_observed is not None and int(oi_observed) > analysis_time:
            raise V1MicroBurstError("V1 micro future OI source.")
        oi_age = None if oi_observed is None else (analysis_time - int(oi_observed)) / MINUTE_MS

        phase_source = _latest_row(srows, analysis_time)
        phase = phase_source.get("temporalMarketPhase") if isinstance(phase_source, Mapping) else None
        phase_time = None if phase_source is None else int(phase_source["analysisTimeMs"])
        phase_quality = phase.get("quality", QUALITY_UNAVAILABLE) if isinstance(phase, Mapping) else QUALITY_UNAVAILABLE
        phase_value = phase.get("phase") if isinstance(phase, Mapping) else None
        phase_history_complete = phase.get("marketPhaseHistoryComplete") if isinstance(phase, Mapping) else False

        context = latest_market_context_at_or_before(analysis_time, market_context_rows, dataset_id=trigger["datasetId"])
        if context is None:
            raise V1MicroBurstError("PHASE4_MARKET_CONTEXT_NO_CAUSAL_ROW")
        context_quality = context.get("dataQuality", QUALITY_PARTIAL)

        price_quality = QUALITY_COMPLETE if candle is not None else QUALITY_UNAVAILABLE
        momentum_quality = QUALITY_COMPLETE if all(value is not None for value in (ret1, ret3, ret5)) else (QUALITY_PARTIAL if candle is not None else QUALITY_UNAVAILABLE)
        taker_quality = QUALITY_COMPLETE if candle is not None and share is not None and signed is not None else (QUALITY_PARTIAL if candle is not None else QUALITY_UNAVAILABLE)
        quality = {
            "price1m": price_quality, "momentum": momentum_quality,
            "runningState": running_quality, "taker": taker_quality,
            "oi": oi_quality if oi_quality in QUALITY_VALUES else QUALITY_PARTIAL,
            "marketPhase": phase_quality if phase_quality in QUALITY_VALUES else QUALITY_PARTIAL,
            "marketContext": context_quality if context_quality in QUALITY_VALUES else QUALITY_PARTIAL,
        }
        reasons: list[str] = []
        missing: list[str] = []
        if candle is None:
            reasons.append("PRICE_1M_CANDLE_UNAVAILABLE")
            missing.extend(["closed1mBar", "analysisPrice", "currentReturnPct"])
        if running_projection["runningStateHistoryComplete"] is False:
            reasons.append("RUNNING_STATE_HISTORY_INCOMPLETE_OBSERVED_EXTREMA_ONLY")
        for name, value in (("return1mPct", ret1), ("return3mPct", ret3), ("return5mPct", ret5), ("takerBuyShare1mPct", share), ("signedTakerFlow1mQuote", signed), ("cumulativeSignedTakerFlowQuoteSinceBurst", cumulative_burst), ("cumulativeSignedTakerFlowQuoteSinceEntry", cumulative_entry)):
            if value is None:
                missing.append(name)
        if oi_quality != QUALITY_COMPLETE:
            reasons.append(f"OI_CONTEXT_{oi_quality}")
        if phase_quality != QUALITY_COMPLETE:
            reasons.append(f"MARKET_PHASE_{phase_quality}")
        if context_quality != QUALITY_COMPLETE:
            reasons.append(f"MARKET_CONTEXT_{context_quality}")

        row = {
            "schemaVersion": V1_MICRO_SCHEMA_VERSION, "engineVersion": V1_MICRO_ENGINE_VERSION,
            "stateId": V1_STATE_ID, "stateVersion": V1_STATE_VERSION, "stateSpecHash": V1_STATE_SPEC_HASH,
            "datasetId": trigger["datasetId"], "lifecycleId": lifecycle_id,
            "symbol": trigger["symbol"], "sourceDirection": trigger["sourceDirection"],
            "entryTimeMs": trigger["entryTimeMs"], "entryPrice": trigger["entryPrice"],
            "canonicalV1DecisionId": trigger["canonicalV1DecisionId"],
            "v1TriggerPathSnapshotId": trigger["pathSnapshotId"],
            "v1FirstTouchAnalysisTimeMs": t_star,
            "microSnapshotId": _micro_snapshot_id(trigger["datasetId"], lifecycle_id, trigger["canonicalV1DecisionId"], analysis_time),
            "analysisTimeMs": analysis_time, "featureCutoffTimeMs": analysis_time,
            "minutesSinceV1Touch": ordinal,
            "closed1mBar": None if candle is None else _candle_projection(candle),
            "analysisPrice": analysis_price, "currentReturnPct": current_return,
            "return1mPct": ret1, "return3mPct": ret3, "return5mPct": ret5,
            "runningState": running_projection,
            "takerBuyShare1mPct": share, "signedTakerFlow1mQuote": signed,
            "cumulativeSignedTakerFlowQuoteSinceBurst": cumulative_burst,
            "cumulativeSignedTakerFlowQuoteSinceEntry": cumulative_entry,
            "oiValueLatest": oi_value, "oiObservedAtMs": oi_observed, "oiAgeMinutes": oi_age,
            "oiQuality": quality["oi"], "oiSourceUniversal5mAnalysisTimeMs": None if u_source is None else u_source["analysisTimeMs"],
            "marketPhase": phase_value, "marketPhaseSourceAnalysisTimeMs": phase_time,
            "marketPhaseAgeMinutes": None if phase_time is None else (analysis_time - phase_time) / MINUTE_MS,
            "marketPhaseQuality": quality["marketPhase"], "marketPhaseHistoryComplete": bool(phase_history_complete),
            "marketContextRowId": context["marketContextRowId"],
            "marketContextSourceAnalysisTimeMs": context["marketContextSourceAnalysisTimeMs"],
            "marketContextAgeMinutes": context["marketContextAgeMinutes"],
            "marketContextQuality": quality["marketContext"],
            "qualityByFamily": quality, "qualityReasons": list(dict.fromkeys(reasons)),
            "missingFeatures": list(dict.fromkeys(missing)),
            "sourceStage5ArtifactSha256": source_stage5_sha,
            "sourceV1TriggerArtifactSha256": source_trigger_sha,
            "sourceUniversal5mArtifactSha256": source_universal_sha,
            "source1mProvider": "BINANCE_FUTURES_KLINE", "source1mInterval": "1m",
        }
        validate_v1_micro_row(row)
        projected.append(row)

    _assert_1m_5m_integrity(t_star=t_star, micro_candles=candles, universal_rows=urows)
    universal_by_time = {int(row["analysisTimeMs"]): row for row in urows}
    for micro_row in projected:
        if micro_row["minutesSinceV1Touch"] in {5, 10, 15}:
            urow = universal_by_time.get(micro_row["analysisTimeMs"])
            if urow is not None and micro_row["runningState"]["runningStateHistoryComplete"] is True and urow["runningState"].get("runningStateHistoryComplete") is True:
                _assert_running_boundary_parity(row=micro_row, universal_row=urow)
    return projected


def build_v1_micro_rows(*, trigger_rows: Sequence[Mapping], stage5_rows: Sequence[Mapping], universal_rows: Sequence[Mapping], market_context_rows: Sequence[Mapping], provider: Micro1mProvider, as_of_time_ms: int, source_stage5_sha: str, source_trigger_sha: str, source_universal_sha: str) -> tuple[list[dict], dict[str, object]]:
    stage5 = _group(stage5_rows)
    universal = _group(universal_rows)
    rows: list[dict] = []
    request_count = 0
    burst_ids: list[str] = []
    burst_required_end_ms: dict[str, int] = {}

    for trigger in trigger_rows:
        lifecycle_id = trigger["lifecycleId"]
        t_star = int(trigger["v1FirstTouchAnalysisTimeMs"])
        required_end = t_star + V1_MICRO_BURST_DURATION_MINUTES * MINUTE_MS
        burst_required_end_ms[lifecycle_id] = required_end
        raw = provider(trigger["symbol"], t_star, required_end, int(as_of_time_ms))
        request_count += 1
        candles = _normalize_source(raw or [], t_star=t_star, as_of_time_ms=int(as_of_time_ms))
        srows = stage5.get(lifecycle_id) or []
        urows = universal.get(lifecycle_id) or []
        projected = _project_v1_micro_rows_for_trigger(
            trigger=trigger, stage5_rows=srows, universal_rows=urows,
            market_context_rows=market_context_rows, candles=candles,
            source_stage5_sha=source_stage5_sha, source_trigger_sha=source_trigger_sha,
            source_universal_sha=source_universal_sha,
        )
        rows.extend(projected)
        burst_ids.append(lifecycle_id)

    return rows, {
        "burstLifecycleIds": sorted(burst_ids),
        "requestCount": request_count,
        "burstRequiredEndMsByLifecycle": burst_required_end_ms,
    }


def _summary(*, root: Path, rows: Sequence[Mapping], trigger_summary: Mapping, metadata: Mapping, source_stage5_sha: str, source_trigger_sha: str, source_universal_sha: str, market_context_manifest: Mapping) -> dict[str, object]:
    burst_ids = sorted({row["lifecycleId"] for row in rows})
    trigger_ids = list(trigger_summary["v1ExactTriggeredLifecycleIds"])
    if burst_ids != trigger_ids:
        raise V1MicroBurstError("burstLifecycleIds exactTriggeredLifecycleIds ile uyuşmuyor.")
    by_lifecycle = _group(rows)
    complete = sum(1 for values in by_lifecycle.values() if all(row["qualityByFamily"]["price1m"] == QUALITY_COMPLETE for row in values))
    gap = len(burst_ids) - complete
    required_ends = metadata["burstRequiredEndMsByLifecycle"]
    return {
        "schemaVersion": V1_MICRO_SCHEMA_VERSION, "engineVersion": V1_MICRO_ENGINE_VERSION,
        "stateId": V1_STATE_ID, "stateVersion": V1_STATE_VERSION, "stateSpecHash": V1_STATE_SPEC_HASH,
        "datasetId": trigger_summary["datasetId"],
        "totalCanonicalLifecycles": trigger_summary["totalCanonicalLifecycles"],
        "v1ExactTriggeredLifecycleCount": trigger_summary["v1ExactTriggeredLifecycleCount"],
        "v1NeverTriggeredCompleteLifecycleCount": trigger_summary["v1NeverTriggeredCompleteLifecycleCount"],
        "v1FirstTouchUnresolvedLifecycleCount": trigger_summary["v1FirstTouchUnresolvedLifecycleCount"],
        "v1EvaluationIncompleteLifecycleCount": trigger_summary["v1EvaluationIncompleteLifecycleCount"],
        "burstLifecycleCount": len(burst_ids), "burstLifecycleIds": burst_ids,
        "expectedRowsPerBurst": 15, "plannedRowCount": len(burst_ids) * 15,
        "persistedRowCount": len(rows), "completeBurstLifecycleCount": complete,
        "burstLifecycleWithGapCount": gap,
        "burstRequiredEndMs": {key: required_ends[key] for key in sorted(required_ends)},
        "micro1mRequestCount": metadata["requestCount"],
        "sourceStage5ArtifactSha256": source_stage5_sha,
        "sourceV1TriggerArtifactSha256": source_trigger_sha,
        "sourceUniversal5mArtifactSha256": source_universal_sha,
        "sourceMarketContextArtifactSha256": market_context_manifest["marketContextSummarySha256"],
        "micro1mArtifactSha256": logical_artifact_sha256(root / V1_MICRO_PATH_RELATIVE),
        "causalClockContract": "T* trigger snapshot; persisted rows are exact closed intervals T*+1..T*+15",
        "runningStateContract": "Universal5m T* seed; shared running_state.py math; cadence-mixed barsSince counters are not persisted",
        "futureLabelSeparation": "CAUSAL_X_ONLY; preTouch/future/final/remaining/postTouch/PeakLock fields forbidden",
    }


def run_v1_micro_1m_artifacts(run_dir: str | Path, *, provider: Micro1mProvider, as_of_time_ms: int) -> dict[str, object]:
    root = Path(run_dir)
    triggers, trigger_summary = load_and_validate_v1_trigger_outputs(root)
    stage5_rows, _ = load_and_validate_stage5_outputs(run_dir=root)
    universal_rows, _ = load_and_validate_universal_5m_outputs(root)
    market_rows, market_manifest = _load_market_context_dependency(root, trigger_summary["datasetId"])
    stage5_sha = logical_artifact_sha256(root / DERIVED_PATH_FILENAME)
    trigger_sha = logical_artifact_sha256(root / V1_TRIGGER_FILENAME)
    universal_sha = logical_artifact_sha256(root / UNIVERSAL_5M_PATH_RELATIVE)
    rows, metadata = build_v1_micro_rows(
        trigger_rows=triggers, stage5_rows=stage5_rows, universal_rows=universal_rows,
        market_context_rows=market_rows, provider=provider, as_of_time_ms=as_of_time_ms,
        source_stage5_sha=stage5_sha, source_trigger_sha=trigger_sha, source_universal_sha=universal_sha,
    )
    store = V1Micro1mArtifactStore(root / V1_MICRO_PATH_RELATIVE)
    store.append_many(rows)
    store.ensure_exists()
    durable = store.payloads_in_file_order()
    if durable != rows:
        raise V1MicroBurstError("V1 micro durable rows generated rows ile exact uyuşmuyor.")
    summary = _summary(root=root, rows=durable, trigger_summary=trigger_summary, metadata=metadata,
                       source_stage5_sha=stage5_sha, source_trigger_sha=trigger_sha,
                       source_universal_sha=universal_sha, market_context_manifest=market_manifest)
    write_json_atomic(root / V1_MICRO_SUMMARY_RELATIVE, summary)
    load_and_validate_v1_micro_1m_outputs(root)
    return summary



def _persisted_candles_from_rows(rows: Sequence[Mapping], *, t_star: int) -> dict[int, Closed1mCandle]:
    """Recover and validate the persisted raw 1m observations without network I/O."""
    candles: dict[int, Closed1mCandle] = {}
    for row in rows:
        bar = row.get("closed1mBar")
        if bar is None:
            continue
        if not isinstance(bar, Mapping):
            raise V1MicroBurstError("Persisted closed1mBar mapping olmalıdır.")
        try:
            candle = Closed1mCandle.from_raw({
                "openTimeMs": bar["openTimeMs"], "closeTimeMs": bar["rawCloseTimeMs"],
                "open": bar["open"], "high": bar["high"], "low": bar["low"], "close": bar["close"],
                "volume": bar["volume"], "quoteVolume": bar["quoteVolume"], "tradeCount": bar["tradeCount"],
                "takerBuyBaseVolume": bar["takerBuyBaseVolume"], "takerBuyQuoteVolume": bar["takerBuyQuoteVolume"],
            })
        except (KeyError, TypeError, ValueError) as error:
            raise V1MicroBurstError(f"Persisted closed1mBar raw contract bozuk: {error}") from error
        if _candle_projection(candle) != dict(bar):
            raise V1MicroBurstError("Persisted closed1mBar canonical raw projection ile uyuşmuyor.")
        if not (t_star <= candle.open_time_ms < t_star + V1_MICRO_BURST_DURATION_MINUTES * MINUTE_MS):
            raise V1MicroBurstError("Persisted closed1mBar required source window dışında.")
        boundary = candle.close_boundary_ms
        if boundary in candles:
            raise V1MicroBurstError(f"Persisted duplicate 1m closeBoundaryMs: {boundary}")
        candles[boundary] = candle
    return candles


def _first_semantic_mismatch(expected: object, actual: object, path: str = "$") -> str | None:
    if isinstance(expected, Mapping) and isinstance(actual, Mapping):
        if set(expected) != set(actual):
            return f"{path} keys"
        for key in expected:
            mismatch = _first_semantic_mismatch(expected[key], actual[key], f"{path}.{key}")
            if mismatch is not None:
                return mismatch
        return None
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            return f"{path} length"
        for index, (left, right) in enumerate(zip(expected, actual)):
            mismatch = _first_semantic_mismatch(left, right, f"{path}[{index}]")
            if mismatch is not None:
                return mismatch
        return None
    if isinstance(expected, (int, float)) and not isinstance(expected, bool) and isinstance(actual, (int, float)) and not isinstance(actual, bool):
        left = float(expected)
        right = float(actual)
        if math.isfinite(left) and math.isfinite(right) and math.isclose(left, right, rel_tol=0.0, abs_tol=1e-12):
            return None
    if expected != actual:
        return path
    return None

def load_and_validate_v1_micro_1m_outputs(run_dir: str | Path) -> tuple[list[dict], dict]:
    root = Path(run_dir)
    triggers, trigger_summary = load_and_validate_v1_trigger_outputs(root)
    stage5_rows, _ = load_and_validate_stage5_outputs(run_dir=root)
    universal_rows, _ = load_and_validate_universal_5m_outputs(root)
    market_rows, market_manifest = _load_market_context_dependency(root, trigger_summary["datasetId"])
    path = root / V1_MICRO_PATH_RELATIVE
    if not artifact_exists(path):
        raise V1MicroBurstError("Canonical V1 micro 1m artifact bulunamadı.")

    # _JsonlIdentityStore performs row-contract validation, including the
    # recursive causal-X forbidden-field guard, for both legacy and sealed
    # representations before semantic re-projection begins.
    rows = V1Micro1mArtifactStore(path).payloads_in_file_order()
    trigger_by_id = {row["lifecycleId"]: row for row in triggers}
    grouped = _group(rows)
    if set(grouped) != set(trigger_by_id):
        raise V1MicroBurstError("Persisted micro burst lifecycle universe exact trigger universe ile uyuşmuyor.")

    stage5_by = _group(stage5_rows)
    universal_by = _group(universal_rows)
    stage5_sha = logical_artifact_sha256(root / DERIVED_PATH_FILENAME)
    trigger_sha = logical_artifact_sha256(root / V1_TRIGGER_FILENAME)
    universal_sha = logical_artifact_sha256(root / UNIVERSAL_5M_PATH_RELATIVE)

    # Full durable semantic rebind: persisted raw 1m observations are the only
    # micro-price source.  All derived causal fields are deterministically
    # re-projected using the exact same pure primitive as the producer and then
    # compared to the persisted rows.  No network access occurs here.
    for lifecycle_id, trigger in trigger_by_id.items():
        values = grouped[lifecycle_id]
        expected_schedule = list(_schedule(trigger["v1FirstTouchAnalysisTimeMs"]))
        if len(values) != V1_MICRO_EXPECTED_ROWS_PER_BURST or [row["analysisTimeMs"] for row in values] != expected_schedule:
            raise V1MicroBurstError("Persisted micro exact 15-row schedule bozuk.")
        srows = stage5_by.get(lifecycle_id) or []
        urows = universal_by.get(lifecycle_id) or []
        t_star = int(trigger["v1FirstTouchAnalysisTimeMs"])
        stage5_t = next((row for row in srows if row["analysisTimeMs"] == t_star), None)
        universal_t = next((row for row in urows if row["analysisTimeMs"] == t_star), None)
        if stage5_t is None or universal_t is None:
            raise V1MicroBurstError("Persisted micro T* source anchor missing.")

        for row in values:
            for field in ("lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice"):
                expected_anchor = trigger[field]
                actual = row[field]
                equal = float(actual) == float(expected_anchor) if field == "entryPrice" else actual == expected_anchor
                if not equal:
                    raise V1MicroBurstError(f"Persisted micro anchor mismatch: {field}")
            if row["canonicalV1DecisionId"] != trigger["canonicalV1DecisionId"] or row["v1FirstTouchAnalysisTimeMs"] != t_star:
                raise V1MicroBurstError("Persisted micro V1 trigger identity mismatch.")
            if row["sourceStage5ArtifactSha256"] != stage5_sha or row["sourceV1TriggerArtifactSha256"] != trigger_sha or row["sourceUniversal5mArtifactSha256"] != universal_sha:
                raise V1MicroBurstError("Persisted micro logical source SHA mismatch.")

        persisted_candles = _persisted_candles_from_rows(values, t_star=t_star)
        expected_rows = _project_v1_micro_rows_for_trigger(
            trigger=trigger,
            stage5_rows=srows,
            universal_rows=urows,
            market_context_rows=market_rows,
            candles=persisted_candles,
            source_stage5_sha=stage5_sha,
            source_trigger_sha=trigger_sha,
            source_universal_sha=universal_sha,
        )
        if len(expected_rows) != len(values):
            raise V1MicroBurstError("Persisted micro semantic reprojection row-count mismatch.")
        for index, (expected, actual) in enumerate(zip(expected_rows, values), 1):
            mismatch = _first_semantic_mismatch(expected, actual)
            if mismatch is not None:
                raise V1MicroBurstError(
                    f"PERSISTED_MICRO_SEMANTIC_REPROJECTION_MISMATCH row={index} path={mismatch}"
                )

    try:
        summary = json.loads((root / V1_MICRO_SUMMARY_RELATIVE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise V1MicroBurstError(f"V1 micro summary okunamadı: {error}") from error
    # Summary is derived attestation only.  Full source-derived row semantics
    # above are authoritative and complete before any summary field is trusted.
    if not isinstance(summary, Mapping) or summary.get("micro1mArtifactSha256") != logical_artifact_sha256(path):
        raise V1MicroBurstError("V1 micro summary artifact SHA mismatch.")
    if summary.get("sourceMarketContextArtifactSha256") != market_manifest["marketContextSummarySha256"]:
        raise V1MicroBurstError("V1 micro summary market-context SHA mismatch.")
    if summary.get("burstLifecycleIds") != sorted(trigger_by_id) or summary.get("persistedRowCount") != len(rows):
        raise V1MicroBurstError("V1 micro summary coverage mismatch.")
    return rows, dict(summary)

