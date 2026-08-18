"""MICRO_FAST_GIVEBACK signals, 15m diagnostics and 5m-basis outcomes.

The trigger is causal and uses only the just-closed 5m candle snapshot produced
by :mod:`micro_reversal`.  Pairing and directional outcomes are later research
enrichments and are never prerequisites for the micro signal.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path

from artifact_catalog import artifact_exists, open_artifact_text, resolve_artifact_path, ArtifactCatalogError
from typing import Callable, Iterable, Mapping, Sequence

from .micro_reversal import (
    FIVE_MINUTES_MS,
    MICRO_FAST_GIVEBACK_WINDOW_MINUTES,
    MINUTE_MS,
    TRIGGERED,
    Closed5mCandle,
    Micro5mProvider,
    MicroReversal5mArtifactStore,
    MicroReversalCycleResult,
    Micro5mDataUnavailableError,
    MicroReversalDecelerationEvent,
    MicroReversalWatchRepository,
    MicroReversalWatchStateStore,
    build_watch_id,
    run_micro_reversal_watch_cycle,
    validate_micro_reversal_path_row,
)


MICRO_FAST_GIVEBACK = "MICRO_FAST_GIVEBACK"
MICRO_FAST_GIVEBACK_PCT_POINTS = 1.50
MICRO_FAST_GIVEBACK_FRACTION = 0.35
MICRO_REVERSAL_SIGNALS_FILENAME = "micro_reversal_signals.jsonl"
MICRO_SIGNAL_SCHEMA_VERSION = "2.1"
MICRO_SIGNAL_ENGINE_VERSION = "2.1-episode-fast-window-outcome"
COMPARISON_BASIS_5M = "5M_CANDLES"

MICRO_ONLY = "MICRO_ONLY"
MICRO_LEADS_15M = "MICRO_LEADS_15M"
MICRO_SAME_TIME_15M = "MICRO_SAME_TIME_15M"
MICRO_LAGS_15M = "MICRO_LAGS_15M"
PAIRING_CLASSIFICATIONS = frozenset({
    MICRO_ONLY, MICRO_LEADS_15M, MICRO_SAME_TIME_15M, MICRO_LAGS_15M,
})

OUTCOME_PENDING = "PENDING"
OUTCOME_COMPLETE = "COMPLETE"
OUTCOME_DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
OUTCOME_STATUSES = frozenset({OUTCOME_PENDING, OUTCOME_COMPLETE, OUTCOME_DATA_UNAVAILABLE})

SHORT_OUTCOME_HORIZONS_MINUTES = (15, 30, 60, 120)
SHORT_MFE_THRESHOLDS_PCT = (1.0, 2.0, 3.0, 5.0)

WRITE_WRITTEN = "WRITTEN"
WRITE_ALREADY_WRITTEN = "ALREADY_WRITTEN"
WRITE_UPDATED = "UPDATED"

_SIGNAL_FIELDS = {
    "schemaVersion", "engineVersion", "signalType", "watchId", "lifecycleId", "symbol",
    "episodeTimeMs", "microStallTimeMs", "microSignalTimeMs", "minutesAfterActivation",
    "originalLongEntryPrice", "microEntryPrice", "runningPeakPrice",
    "runningPeakReturnPct", "currentReturnPct", "givebackPctPoints",
    "givebackFraction", "v02StateAtTrigger", "dataQuality",
    "pairingClassification", "v02SignalTimeMs", "v02EntryPrice",
    "leadTimeVs15mMinutes", "shortEntryImprovementPct", "comparisonBasis",
    "microOutcome", "v02Outcome",
}
_OUTCOME_FIELDS = {
    "status", "entryTimeMs", "entryPrice", "horizons",
    "timeToShortMfeMinutes", "timeToShort1PctMinutes",
    "timeToShort2PctMinutes", "timeToShort3PctMinutes",
}
_HORIZON_FIELDS = {
    "quality", "expected5mBarCount", "observed5mBarCount",
    "shortMfePct", "shortMaePct", "mfeAtLeast1Pct", "mfeAtLeast2Pct",
    "mfeAtLeast3Pct", "mfeAtLeast5Pct",
}
_IMMUTABLE_SIGNAL_FIELDS = (
    "schemaVersion", "engineVersion", "signalType", "watchId", "lifecycleId", "symbol",
    "episodeTimeMs", "microStallTimeMs", "microSignalTimeMs", "minutesAfterActivation",
    "originalLongEntryPrice", "microEntryPrice", "runningPeakPrice",
    "runningPeakReturnPct", "currentReturnPct", "givebackPctPoints",
    "givebackFraction", "v02StateAtTrigger", "dataQuality", "comparisonBasis",
)


class MicroFastGivebackError(RuntimeError):
    pass


class MicroSignalCorruptionError(MicroFastGivebackError):
    pass


class MicroSignalIdentityConflict(MicroFastGivebackError):
    pass


def _canonical_json(payload: Mapping) -> str:
    return json.dumps(
        dict(payload), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def _nonempty(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} non-empty str olmalıdır.")
    return value


def _timestamp(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise TypeError(f"{name} non-negative int olmalıdır.")
    return value


def _positive(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} numeric olmalıdır.")
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"{name} finite ve > 0 olmalıdır.")
    return number


def _finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} numeric olmalıdır.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} finite olmalıdır.")
    return number


def _atomic_write_jsonl(path: Path, rows: Sequence[Mapping]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(_canonical_json(row) + "\n" for row in rows).encode("utf-8")
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            if temporary.exists():
                temporary.unlink()
        except OSError:
            pass
        raise


def _giveback_threshold_active(path_row: Mapping) -> bool:
    validate_micro_reversal_path_row(path_row)
    fraction = path_row["givebackFraction"]
    return bool(
        _finite(path_row["givebackPctPoints"], "givebackPctPoints")
        >= MICRO_FAST_GIVEBACK_PCT_POINTS
        and fraction is not None
        and _finite(fraction, "givebackFraction") >= MICRO_FAST_GIVEBACK_FRACTION
    )


def is_micro_fast_giveback(path_row: Mapping) -> bool:
    """Frozen V0.2 GIVEBACK rule, evaluated on one causal 5m snapshot."""
    stall_time = path_row.get("microStallTimeMs")
    analysis_time = path_row.get("analysisTimeMs")
    inside_fast_window = bool(
        isinstance(stall_time, int) and not isinstance(stall_time, bool)
        and isinstance(analysis_time, int) and not isinstance(analysis_time, bool)
        and 0 <= analysis_time - stall_time
        <= MICRO_FAST_GIVEBACK_WINDOW_MINUTES * MINUTE_MS
    )
    return bool(
        path_row.get("microStalled") is True
        and inside_fast_window
        and _giveback_threshold_active(path_row)
    )


def _empty_horizon(minutes: int) -> dict[str, object]:
    return {
        "quality": OUTCOME_PENDING,
        "expected5mBarCount": minutes // 5,
        "observed5mBarCount": 0,
        "shortMfePct": None,
        "shortMaePct": None,
        "mfeAtLeast1Pct": None,
        "mfeAtLeast2Pct": None,
        "mfeAtLeast3Pct": None,
        "mfeAtLeast5Pct": None,
    }


def empty_short_outcome(entry_time_ms: int, entry_price: float) -> dict[str, object]:
    _timestamp(entry_time_ms, "entry_time_ms")
    price = _positive(entry_price, "entry_price")
    return {
        "status": OUTCOME_PENDING,
        "entryTimeMs": entry_time_ms,
        "entryPrice": price,
        "horizons": {
            f"{minutes}m": _empty_horizon(minutes)
            for minutes in SHORT_OUTCOME_HORIZONS_MINUTES
        },
        "timeToShortMfeMinutes": None,
        "timeToShort1PctMinutes": None,
        "timeToShort2PctMinutes": None,
        "timeToShort3PctMinutes": None,
    }


def _validate_horizon(value: Mapping, minutes: int) -> None:
    if not isinstance(value, Mapping) or set(value) != _HORIZON_FIELDS:
        raise ValueError("SHORT horizon alan sözleşmesi bozuk.")
    if value["quality"] not in OUTCOME_STATUSES:
        raise ValueError("SHORT horizon quality geçersiz.")
    if value["expected5mBarCount"] != minutes // 5:
        raise ValueError("SHORT horizon expected bar count bozuk.")
    observed = value["observed5mBarCount"]
    if isinstance(observed, bool) or not isinstance(observed, int) or not 0 <= observed <= minutes // 5:
        raise ValueError("SHORT horizon observed bar count bozuk.")
    numeric = (value["shortMfePct"], value["shortMaePct"])
    flags = tuple(value[f"mfeAtLeast{int(threshold)}Pct"] for threshold in SHORT_MFE_THRESHOLDS_PCT)
    if value["quality"] == OUTCOME_COMPLETE:
        mfe = _finite(numeric[0], "shortMfePct")
        mae = _finite(numeric[1], "shortMaePct")
        if mfe < -1e-12 or mae > 1e-12 or observed != minutes // 5:
            raise ValueError("SHORT MFE/MAE yön sözleşmesi bozuk.")
        expected_flags = tuple(mfe >= threshold for threshold in SHORT_MFE_THRESHOLDS_PCT)
        if flags != expected_flags:
            raise ValueError("SHORT MFE threshold flag sözleşmesi bozuk.")
    elif any(item is not None for item in (*numeric, *flags)):
        raise ValueError("Eksik SHORT horizon numeric sonuç taşıyamaz.")


def validate_short_outcome(value: Mapping) -> None:
    if not isinstance(value, Mapping) or set(value) != _OUTCOME_FIELDS:
        raise ValueError("SHORT outcome alan sözleşmesi bozuk.")
    if value["status"] not in OUTCOME_STATUSES:
        raise ValueError("SHORT outcome status geçersiz.")
    _timestamp(value["entryTimeMs"], "outcome.entryTimeMs")
    _positive(value["entryPrice"], "outcome.entryPrice")
    horizons = value["horizons"]
    expected_keys = {f"{minutes}m" for minutes in SHORT_OUTCOME_HORIZONS_MINUTES}
    if not isinstance(horizons, Mapping) or set(horizons) != expected_keys:
        raise ValueError("SHORT outcome horizon key sözleşmesi bozuk.")
    for minutes in SHORT_OUTCOME_HORIZONS_MINUTES:
        _validate_horizon(horizons[f"{minutes}m"], minutes)
    for name in (
        "timeToShortMfeMinutes", "timeToShort1PctMinutes",
        "timeToShort2PctMinutes", "timeToShort3PctMinutes",
    ):
        timing = value[name]
        if timing is not None and (
            isinstance(timing, bool) or not isinstance(timing, int)
            or timing <= 0 or timing > 120 or timing % 5 != 0
        ):
            raise ValueError(f"{name} 5m hizalı 1..120/None olmalıdır.")
    qualities = [horizons[f"{minutes}m"]["quality"] for minutes in SHORT_OUTCOME_HORIZONS_MINUTES]
    if value["status"] == OUTCOME_COMPLETE and any(q != OUTCOME_COMPLETE for q in qualities):
        raise ValueError("COMPLETE outcome tüm horizonları COMPLETE gerektirir.")


def validate_micro_signal(row: Mapping) -> None:
    if not isinstance(row, Mapping) or set(row) != _SIGNAL_FIELDS:
        raise ValueError("Micro signal alan sözleşmesi bozuk.")
    if row["schemaVersion"] != MICRO_SIGNAL_SCHEMA_VERSION:
        raise ValueError("Micro signal schemaVersion uyuşmuyor.")
    if row["engineVersion"] != MICRO_SIGNAL_ENGINE_VERSION:
        raise ValueError("Micro signal engineVersion uyuşmuyor.")
    if row["signalType"] != MICRO_FAST_GIVEBACK:
        raise ValueError("Micro signal type geçersiz.")
    lifecycle_id = _nonempty(row["lifecycleId"], "lifecycleId")
    _nonempty(row["symbol"], "symbol")
    episode = _timestamp(row["episodeTimeMs"], "episodeTimeMs")
    if row["watchId"] != build_watch_id(lifecycle_id, episode):
        raise ValueError("Micro signal watchId episode identity bozuk.")
    micro_stall = _timestamp(row["microStallTimeMs"], "microStallTimeMs")
    signal_time = _timestamp(row["microSignalTimeMs"], "microSignalTimeMs")
    minutes = row["minutesAfterActivation"]
    if (
        isinstance(minutes, bool) or not isinstance(minutes, int)
        or minutes <= 0 or minutes % 5
        or signal_time - episode != minutes * MINUTE_MS
        or not episode <= micro_stall <= signal_time
    ):
        raise ValueError("Micro signal episode/micro-stall zamanı bozuk.")
    entry = _positive(row["originalLongEntryPrice"], "originalLongEntryPrice")
    micro_price = _positive(row["microEntryPrice"], "microEntryPrice")
    peak = _positive(row["runningPeakPrice"], "runningPeakPrice")
    peak_return = _finite(row["runningPeakReturnPct"], "runningPeakReturnPct")
    current_return = _finite(row["currentReturnPct"], "currentReturnPct")
    giveback = _finite(row["givebackPctPoints"], "givebackPctPoints")
    fraction = _finite(row["givebackFraction"], "givebackFraction")
    if not math.isclose(peak_return, (peak / entry - 1.0) * 100.0, abs_tol=1e-7, rel_tol=0.0):
        raise ValueError("Micro signal running peak return bozuk.")
    if not math.isclose(current_return, (micro_price / entry - 1.0) * 100.0, abs_tol=1e-7, rel_tol=0.0):
        raise ValueError("Micro signal current return/entry close bozuk.")
    if not math.isclose(giveback, peak_return - current_return, abs_tol=1e-7, rel_tol=0.0):
        raise ValueError("Micro signal giveback formülü bozuk.")
    if peak_return <= 0.0 or not math.isclose(fraction, giveback / peak_return, abs_tol=1e-7, rel_tol=0.0):
        raise ValueError("Micro signal relative giveback formülü bozuk.")
    if giveback < MICRO_FAST_GIVEBACK_PCT_POINTS or fraction < MICRO_FAST_GIVEBACK_FRACTION:
        raise ValueError("Micro signal frozen V0.2 GIVEBACK şartlarını sağlamıyor.")
    if not 0 <= signal_time - micro_stall <= MICRO_FAST_GIVEBACK_WINDOW_MINUTES * MINUTE_MS:
        raise ValueError("Micro signal FAST_GIVEBACK +15m window dışında.")
    _nonempty(row["v02StateAtTrigger"], "v02StateAtTrigger")
    if row["dataQuality"] != OUTCOME_COMPLETE:
        raise ValueError("Micro signal yalnız COMPLETE snapshot'tan üretilebilir.")
    classification = row["pairingClassification"]
    if classification not in PAIRING_CLASSIFICATIONS:
        raise ValueError("Micro/15m pairing classification geçersiz.")
    v02_time = row["v02SignalTimeMs"]
    v02_price = row["v02EntryPrice"]
    lead = row["leadTimeVs15mMinutes"]
    improvement = row["shortEntryImprovementPct"]
    if classification == MICRO_ONLY:
        if any(value is not None for value in (v02_time, v02_price, lead, improvement, row["v02Outcome"])):
            raise ValueError("MICRO_ONLY 15m comparator alanı taşıyamaz.")
    else:
        comparator_time = _timestamp(v02_time, "v02SignalTimeMs")
        comparator_price = _positive(v02_price, "v02EntryPrice")
        if (comparator_time - signal_time) % FIVE_MINUTES_MS != 0:
            raise ValueError("15m comparator 5m sınırına hizalı olmalıdır.")
        expected_lead = (comparator_time - signal_time) // MINUTE_MS
        if lead != expected_lead:
            raise ValueError("leadTimeVs15mMinutes formülü bozuk.")
        expected_class = (
            MICRO_SAME_TIME_15M if expected_lead == 0
            else MICRO_LEADS_15M if expected_lead > 0
            else MICRO_LAGS_15M
        )
        if classification != expected_class:
            raise ValueError("Pairing classification/lead uyuşmuyor.")
        expected_improvement = (micro_price - comparator_price) / comparator_price * 100.0
        if not math.isclose(_finite(improvement, "shortEntryImprovementPct"), expected_improvement, abs_tol=1e-7, rel_tol=0.0):
            raise ValueError("SHORT entry improvement formülü bozuk.")
        validate_short_outcome(row["v02Outcome"])
    if row["comparisonBasis"] != COMPARISON_BASIS_5M:
        raise ValueError("comparisonBasis yalnız 5M_CANDLES olabilir.")
    validate_short_outcome(row["microOutcome"])
    _canonical_json(row)


def build_micro_signal(path_row: Mapping, *, v02_state_at_trigger: str) -> dict[str, object]:
    validate_micro_reversal_path_row(path_row)
    if path_row["status"] != TRIGGERED or not is_micro_fast_giveback(path_row):
        raise ValueError("Yalnız trigger olmuş uygun micro path satırı signal üretebilir.")
    entry = float(path_row["originalLongEntryPrice"])
    micro_price = float(path_row["currentPrice"])
    peak_return = float(path_row["microRunningPeakReturnPct"])
    current_return = (micro_price / entry - 1.0) * 100.0
    signal_time = int(path_row["analysisTimeMs"])
    row = {
        "schemaVersion": MICRO_SIGNAL_SCHEMA_VERSION,
        "engineVersion": MICRO_SIGNAL_ENGINE_VERSION,
        "signalType": MICRO_FAST_GIVEBACK,
        "watchId": path_row["watchId"],
        "lifecycleId": path_row["lifecycleId"],
        "symbol": path_row["symbol"],
        "episodeTimeMs": path_row["episodeTimeMs"],
        "microStallTimeMs": path_row["microStallTimeMs"],
        "microSignalTimeMs": signal_time,
        "minutesAfterActivation": path_row["minutesSinceActivation"],
        "originalLongEntryPrice": entry,
        "microEntryPrice": micro_price,
        "runningPeakPrice": float(path_row["microRunningPeakPrice"]),
        "runningPeakReturnPct": peak_return,
        "currentReturnPct": current_return,
        "givebackPctPoints": peak_return - current_return,
        "givebackFraction": (peak_return - current_return) / peak_return,
        "v02StateAtTrigger": _nonempty(v02_state_at_trigger, "v02_state_at_trigger"),
        "dataQuality": OUTCOME_COMPLETE,
        "pairingClassification": MICRO_ONLY,
        "v02SignalTimeMs": None,
        "v02EntryPrice": None,
        "leadTimeVs15mMinutes": None,
        "shortEntryImprovementPct": None,
        "comparisonBasis": COMPARISON_BASIS_5M,
        "microOutcome": empty_short_outcome(signal_time, micro_price),
        "v02Outcome": None,
    }
    validate_micro_signal(row)
    return row


class MicroReversalSignalStore:
    """One current, atomically rewritten diagnostic record per watch episode."""
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._rows: dict[str, dict] = {}
        self._read_only_sealed = False
        self._load()

    def _load(self) -> None:
        if not artifact_exists(self.path):
            return
        try:
            physical = resolve_artifact_path(self.path, require_exists=True)
            self._read_only_sealed = physical.name.endswith(".jsonl.zst")
            with open_artifact_text(self.path) as handle:
                lines = handle.read().splitlines()
            for line_number, raw in enumerate(lines, 1):
                if not raw.strip():
                    raise ValueError(f"{line_number}: boş signal JSONL satırı")
                row = json.loads(raw)
                validate_micro_signal(row)
                key = str(row["watchId"])
                if key in self._rows:
                    raise ValueError(f"{line_number}: duplicate watchId {key}")
                self._rows[key] = copy.deepcopy(row)
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as error:
            raise MicroSignalCorruptionError(f"Micro signal artifact okunamadı: {error}") from error

    def _assert_writable(self) -> None:
        if self._read_only_sealed:
            raise ArtifactCatalogError(
                f"Sealed artifact read-only; write reddedildi: {self.path.name}"
            )

    def _flush(self) -> None:
        self._assert_writable()
        _atomic_write_jsonl(self.path, [self._rows[key] for key in sorted(self._rows)])

    def get(self, watch_id: str) -> dict | None:
        row = self._rows.get(watch_id)
        return None if row is None else copy.deepcopy(row)

    def rows(self) -> tuple[dict, ...]:
        return tuple(copy.deepcopy(self._rows[key]) for key in sorted(self._rows))

    def append_signal_if_absent(self, row: Mapping) -> str:
        self._assert_writable()
        validate_micro_signal(row)
        key = str(row["watchId"])
        existing = self._rows.get(key)
        if existing is not None:
            for field in _IMMUTABLE_SIGNAL_FIELDS:
                if existing[field] != row[field]:
                    raise MicroSignalIdentityConflict(
                        f"Aynı watch episode farklı micro signal üretti: {key}/{field}"
                    )
            return WRITE_ALREADY_WRITTEN
        self._rows[key] = copy.deepcopy(dict(row))
        self._flush()
        return WRITE_WRITTEN

    def replace_enrichment(self, row: Mapping) -> str:
        self._assert_writable()
        validate_micro_signal(row)
        key = str(row["watchId"])
        existing = self._rows.get(key)
        if existing is None:
            raise KeyError(f"Micro signal bulunamadı: {key}")
        for field in _IMMUTABLE_SIGNAL_FIELDS:
            if existing[field] != row[field]:
                raise MicroSignalIdentityConflict(f"Immutable micro signal alanı değişti: {field}")
        if _canonical_json(existing) == _canonical_json(row):
            return WRITE_ALREADY_WRITTEN
        self._rows[key] = copy.deepcopy(dict(row))
        self._flush()
        return WRITE_UPDATED


@dataclass(frozen=True, slots=True)
class V02FastGivebackEvent:
    watch_id: str
    lifecycle_id: str
    symbol: str
    episode_time_ms: int
    signal_time_ms: int
    entry_price: float

    def __post_init__(self) -> None:
        _nonempty(self.lifecycle_id, "lifecycle_id")
        _nonempty(self.symbol, "symbol")
        episode = _timestamp(self.episode_time_ms, "episode_time_ms")
        if self.watch_id != build_watch_id(self.lifecycle_id, episode):
            raise ValueError("V0.2 comparator watchId episode identity bozuk.")
        signal_time = _timestamp(self.signal_time_ms, "signal_time_ms")
        if signal_time % FIVE_MINUTES_MS != 0:
            raise ValueError("V0.2 signal_time_ms 5m kapanış sınırına hizalı olmalıdır.")
        _positive(self.entry_price, "entry_price")


def pair_v02_fast_giveback(
    store: MicroReversalSignalStore,
    event: V02FastGivebackEvent,
) -> str:
    row = store.get(event.watch_id)
    if row is None:
        return WRITE_ALREADY_WRITTEN
    if (
        row["symbol"] != event.symbol
        or row["lifecycleId"] != event.lifecycle_id
        or row["episodeTimeMs"] != event.episode_time_ms
    ):
        raise MicroSignalIdentityConflict("15m comparator watch episode identity uyuşmuyor.")
    existing_time = row["v02SignalTimeMs"]
    existing_price = row["v02EntryPrice"]
    if existing_time is not None and (
        existing_time != event.signal_time_ms or float(existing_price) != float(event.entry_price)
    ):
        raise MicroSignalIdentityConflict("Watch episode için 15m comparator değişti.")
    lead = (event.signal_time_ms - row["microSignalTimeMs"]) // MINUTE_MS
    row.update({
        "pairingClassification": (
            MICRO_SAME_TIME_15M if lead == 0
            else MICRO_LEADS_15M if lead > 0
            else MICRO_LAGS_15M
        ),
        "v02SignalTimeMs": event.signal_time_ms,
        "v02EntryPrice": float(event.entry_price),
        "leadTimeVs15mMinutes": lead,
        "shortEntryImprovementPct": (
            float(row["microEntryPrice"]) - float(event.entry_price)
        ) / float(event.entry_price) * 100.0,
        "v02Outcome": row["v02Outcome"] or empty_short_outcome(
            event.signal_time_ms, event.entry_price
        ),
    })
    return store.replace_enrichment(row)


def _complete_horizon(
    entry_price: float,
    candles: Sequence[Closed5mCandle],
    minutes: int,
) -> dict[str, object]:
    minimum_low = min(float(candle.low) for candle in candles if candle.low is not None)
    maximum_high = max(float(candle.high) for candle in candles)
    short_mfe = max(0.0, (entry_price - minimum_low) / entry_price * 100.0)
    short_mae = min(0.0, (entry_price - maximum_high) / entry_price * 100.0)
    return {
        "quality": OUTCOME_COMPLETE,
        "expected5mBarCount": minutes // 5,
        "observed5mBarCount": len(candles),
        "shortMfePct": short_mfe,
        "shortMaePct": short_mae,
        **{
            f"mfeAtLeast{int(threshold)}Pct": short_mfe >= threshold
            for threshold in SHORT_MFE_THRESHOLDS_PCT
        },
    }


def build_short_outcome_5m(
    *,
    entry_time_ms: int,
    entry_price: float,
    raw_candles: Sequence[Mapping | Sequence],
    as_of_time_ms: int,
) -> dict[str, object]:
    """Directional SHORT excursion from entry close using future closed 5m bars."""
    entry_time = _timestamp(entry_time_ms, "entry_time_ms")
    price = _positive(entry_price, "entry_price")
    as_of = _timestamp(as_of_time_ms, "as_of_time_ms")
    by_analysis: dict[int, Closed5mCandle] = {}
    for raw in raw_candles:
        candle = Closed5mCandle.from_raw(raw)
        if candle.low is None:
            raise ValueError("SHORT outcome 5m low gerektirir.")
        analysis = candle.analysis_time_ms
        if not entry_time < analysis <= entry_time + 120 * MINUTE_MS:
            continue
        if analysis > as_of:
            continue
        previous = by_analysis.get(analysis)
        if previous is not None and previous != candle:
            raise ValueError("Aynı outcome 5m close zamanı farklı candle içeriyor.")
        by_analysis[analysis] = candle

    outcome = empty_short_outcome(entry_time, price)
    for minutes in SHORT_OUTCOME_HORIZONS_MINUTES:
        target = entry_time + minutes * MINUTE_MS
        expected = tuple(range(entry_time + FIVE_MINUTES_MS, target + 1, FIVE_MINUTES_MS))
        observed = [by_analysis[value] for value in expected if value in by_analysis]
        key = f"{minutes}m"
        if target > as_of:
            outcome["horizons"][key]["observed5mBarCount"] = len(observed)
        elif len(observed) != len(expected):
            outcome["horizons"][key] = {
                **_empty_horizon(minutes),
                "quality": OUTCOME_DATA_UNAVAILABLE,
                "observed5mBarCount": len(observed),
            }
        else:
            outcome["horizons"][key] = _complete_horizon(price, observed, minutes)

    qualities = [outcome["horizons"][f"{m}m"]["quality"] for m in SHORT_OUTCOME_HORIZONS_MINUTES]
    if all(quality == OUTCOME_COMPLETE for quality in qualities):
        outcome["status"] = OUTCOME_COMPLETE
        full = [
            by_analysis[value]
            for value in range(
                entry_time + FIVE_MINUTES_MS,
                entry_time + 120 * MINUTE_MS + 1,
                FIVE_MINUTES_MS,
            )
        ]
        lows = [float(candle.low) for candle in full if candle.low is not None]
        final_mfe = outcome["horizons"]["120m"]["shortMfePct"]
        if final_mfe > 0.0:
            minimum = min(lows)
            outcome["timeToShortMfeMinutes"] = next(
                (candle.analysis_time_ms - entry_time) // MINUTE_MS
                for candle in full if math.isclose(float(candle.low), minimum, abs_tol=1e-12, rel_tol=0.0)
            )
        for threshold in (1, 2, 3):
            target_price = price * (1.0 - threshold / 100.0)
            hit = next(
                (
                    (candle.analysis_time_ms - entry_time) // MINUTE_MS
                    for candle in full if float(candle.low) <= target_price
                ),
                None,
            )
            outcome[f"timeToShort{threshold}PctMinutes"] = hit
    elif (
        as_of >= entry_time + 120 * MINUTE_MS
        and any(quality == OUTCOME_DATA_UNAVAILABLE for quality in qualities)
    ):
        outcome["status"] = OUTCOME_DATA_UNAVAILABLE
    validate_short_outcome(outcome)
    return outcome


def evaluate_signal_outcomes(
    *,
    store: MicroReversalSignalStore,
    provider: Micro5mProvider,
    as_of_time_ms: int,
) -> int:
    """Enrich micro and paired V0.2 entries on the identical 5m candle basis."""
    updated = 0
    for original in store.rows():
        row = copy.deepcopy(original)
        legs = [("microOutcome", row["microSignalTimeMs"], row["microEntryPrice"])]
        if row["v02Outcome"] is not None:
            legs.append(("v02Outcome", row["v02SignalTimeMs"], row["v02EntryPrice"]))
        for field, entry_time, entry_price in legs:
            if row[field]["status"] in {OUTCOME_COMPLETE, OUTCOME_DATA_UNAVAILABLE}:
                continue
            if as_of_time_ms < entry_time + FIVE_MINUTES_MS:
                continue
            try:
                raw = provider(
                    row["symbol"], entry_time,
                    entry_time + 120 * MINUTE_MS, as_of_time_ms,
                )
                row[field] = build_short_outcome_5m(
                    entry_time_ms=entry_time,
                    entry_price=entry_price,
                    raw_candles=raw,
                    as_of_time_ms=as_of_time_ms,
                )
            except (Micro5mDataUnavailableError, TypeError, ValueError):
                row[field] = build_short_outcome_5m(
                    entry_time_ms=entry_time,
                    entry_price=entry_price,
                    raw_candles=(),
                    as_of_time_ms=as_of_time_ms,
                )
        if _canonical_json(row) != _canonical_json(original):
            store.replace_enrichment(row)
            updated += 1
    return updated


def _resolve_v02_state(
    source: Mapping[str, str] | Callable[[str, int], str],
    watch_id: str,
    signal_time_ms: int,
) -> str:
    value = (
        source(watch_id, signal_time_ms)
        if callable(source) else source.get(watch_id)
    )
    return _nonempty(value, "v02_state_at_trigger")


@dataclass(frozen=True, slots=True)
class MicroFastGivebackCycleResult:
    watch_cycle: MicroReversalCycleResult
    written_signal_count: int
    duplicate_signal_count: int
    paired_15m_count: int
    outcome_updated_signal_count: int


def run_micro_fast_giveback_cycle(
    *,
    repository: MicroReversalWatchRepository,
    state_store: MicroReversalWatchStateStore,
    path_store: MicroReversal5mArtifactStore,
    signal_store: MicroReversalSignalStore,
    deceleration_events: Iterable[MicroReversalDecelerationEvent],
    v02_fast_giveback_events: Iterable[V02FastGivebackEvent],
    v02_state_at_trigger: Mapping[str, str] | Callable[[str, int], str],
    provider: Micro5mProvider,
    as_of_time_ms: int,
    evaluate_outcomes: bool = True,
) -> MicroFastGivebackCycleResult:
    watch_result = run_micro_reversal_watch_cycle(
        repository=repository,
        state_store=state_store,
        artifact_store=path_store,
        deceleration_events=deceleration_events,
        provider=provider,
        as_of_time_ms=as_of_time_ms,
        trigger_predicate=is_micro_fast_giveback,
    )
    written = duplicates = 0
    for path_row in path_store.rows():
        if path_row["status"] != TRIGGERED:
            continue
        existing_signal = signal_store.get(str(path_row["watchId"]))
        if existing_signal is not None:
            if (
                existing_signal["microSignalTimeMs"] != path_row["analysisTimeMs"]
                or existing_signal["microEntryPrice"] != path_row["currentPrice"]
            ):
                raise MicroSignalIdentityConflict(
                    "Micro path trigger ile durable signal identity uyuşmuyor."
                )
            duplicates += 1
            continue
        signal = build_micro_signal(
            path_row,
            v02_state_at_trigger=_resolve_v02_state(
                v02_state_at_trigger,
                str(path_row["watchId"]),
                int(path_row["analysisTimeMs"]),
            ),
        )
        result = signal_store.append_signal_if_absent(signal)
        if result == WRITE_WRITTEN:
            written += 1
        else:
            duplicates += 1

    paired = 0
    for comparator in v02_fast_giveback_events:
        if pair_v02_fast_giveback(signal_store, comparator) == WRITE_UPDATED:
            paired += 1
    outcome_updates = (
        evaluate_signal_outcomes(
            store=signal_store, provider=provider, as_of_time_ms=as_of_time_ms
        )
        if evaluate_outcomes else 0
    )
    return MicroFastGivebackCycleResult(
        watch_result, written, duplicates, paired, outcome_updates
    )
