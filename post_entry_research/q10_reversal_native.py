"""Native Q10 reversal completeness layer.

This module does not define a new reversal hypothesis.  It projects the frozen
Character Reversal V0.2 state, the frozen no-stall 5m FRONT_RUN timing rule and
15m FAST_GIVEBACK fallback onto durable causal-X and future-Y artifacts.  Raw
5m market data is reused from Universal5m whenever that canonical source covers
a boundary; only genuinely uncovered future outcome tail bars may be fetched.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from datetime import datetime
from collections import defaultdict
from pathlib import Path
from typing import Callable, Mapping, Sequence

from artifact_catalog import artifact_exists, logical_artifact_sha256, open_artifact_text
from market_breadth import latest_market_context_at_or_before

from .artifacts import _JsonlIdentityStore
from .collector import FEATURE_PATH_FILENAME, MARKET_STRUCTURE_RAW_FILENAME
from .derived import load_and_validate_stage4_inputs, load_and_validate_stage5_outputs
from .derived_artifacts import DERIVED_PATH_FILENAME, write_json_atomic
from .micro_fast_giveback import (
    OUTCOME_COMPLETE,
    OUTCOME_DATA_UNAVAILABLE,
    OUTCOME_PENDING,
    SHORT_OUTCOME_HORIZONS_MINUTES,
    build_short_outcome_5m,
    validate_short_outcome,
)
from .micro_no_stall_counterfactual import qualifies_front_run_no_stall
from .reversal_5m_research import REVERSAL_5M_RESEARCH_WINDOW_MINUTES
from .micro_reversal import (
    FIVE_MINUTES_MS,
    MINUTE_MS,
    Closed5mCandle,
    Micro5mProvider,
    MicroReversalDecelerationEvent,
    MicroReversalWatchState,
    _build_path_row,
)
from .profit_management.micro_burst import _load_market_context_dependency
from .universal_5m import (
    UNIVERSAL_5M_HORIZON_MINUTES,
    UNIVERSAL_5M_PATH_RELATIVE,
    load_and_validate_universal_5m_outputs,
)
from .v02_reversal import (
    DECELERATION,
    EXPANSION,
    V02_PATH_FILENAME,
    build_v02_reversal_path,
)

Q10_NATIVE_DIR = Path("reversal_native")
Q10_TAIL_PATH_RELATIVE = Q10_NATIVE_DIR / "q10_reversal_5m_tail.jsonl"
Q10_TAIL_SUMMARY_RELATIVE = Q10_NATIVE_DIR / "q10_reversal_5m_tail_summary.json"
Q10_CAUSAL_PATH_RELATIVE = Q10_NATIVE_DIR / "q10_reversal_causal.jsonl"
Q10_CAUSAL_SUMMARY_RELATIVE = Q10_NATIVE_DIR / "q10_reversal_causal_summary.json"
Q10_OUTCOME_PATH_RELATIVE = Q10_NATIVE_DIR / "q10_reversal_outcomes.jsonl"
Q10_OUTCOME_SUMMARY_RELATIVE = Q10_NATIVE_DIR / "q10_reversal_outcomes_summary.json"

Q10_TAIL_SCHEMA_VERSION = "1.0"
Q10_TAIL_ENGINE_VERSION = "1.0-canonical-market-bar-tail"
Q10_CAUSAL_SCHEMA_VERSION = "1.0"
Q10_CAUSAL_ENGINE_VERSION = "1.0-native-q10-completeness"
Q10_OUTCOME_SCHEMA_VERSION = "1.0"
Q10_OUTCOME_ENGINE_VERSION = "1.0-existing-short-outcome"
Q10_OUTCOME_LABEL_DEFINITION_VERSION = "1.0-existing-5m-short-outcome"

FRONT_RUN = "FRONT_RUN"
FAST_GIVEBACK = "FAST_GIVEBACK"
TRIGGERED = "TRIGGERED"
NOT_TRIGGERED = "NOT_TRIGGERED"
NOT_EVALUABLE = "NOT_EVALUABLE"
RESOLVED = "RESOLVED"
UNRESOLVED = "UNRESOLVED"
NO_ENTRY = "NO_ENTRY"
COMPLETE = "COMPLETE"
PARTIAL = "PARTIAL"
UNAVAILABLE = "UNAVAILABLE"

_Q10_FORBIDDEN_PREFIXES = (
    "future", "final", "eventual", "remaining", "posttouch", "pretouch",
    "truebad", "falsebad", "shortmfe", "shortmae", "outcome",
)

_Q10_ENTRY_5M_GEOMETRY_FIELDS = {
    "rangeAbs", "bodyAbs", "bodyPct", "upperWickAbs", "lowerWickAbs",
    "entry5mUpperWickPct", "entry5mLowerWickPct", "entry5mRangePct",
    "upperWickPctOfRange", "lowerWickPctOfRange", "entry5mCloseLocation",
}


class Q10ReversalNativeError(RuntimeError):
    pass


class Q10ReversalNativeIntegrityError(Q10ReversalNativeError):
    pass


def _canonical(value: Mapping) -> str:
    return json.dumps(dict(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha_identity(*parts: object, prefix: str) -> str:
    payload = "\n".join(str(part) for part in parts).encode("utf-8")
    return prefix + hashlib.sha256(payload).hexdigest()


def _run_dataset_id(root: Path) -> str:
    try:
        payload = json.loads((root / "run_metadata.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise Q10ReversalNativeIntegrityError(f"Q10 run_metadata okunamadı: {error}") from error
    value = payload.get("datasetId") if isinstance(payload, Mapping) else None
    if not isinstance(value, str) or not value.strip():
        raise Q10ReversalNativeIntegrityError("Q10 datasetId non-empty olmalıdır.")
    return value


def q10_market_bar_id(dataset_id: str, symbol: str, close_boundary_ms: int) -> str:
    return _sha_identity(dataset_id, symbol, close_boundary_ms, prefix="Q10BAR:")


def q10_episode_id(dataset_id: str, lifecycle_id: str, episode_time_ms: int) -> str:
    return _sha_identity(dataset_id, lifecycle_id, episode_time_ms, prefix="Q10EP:")


def q10_entry_id(
    episode_id: str, entry_family: str, entry_source_observation_id: str, entry_time_ms: int,
) -> str:
    return _sha_identity(
        episode_id, entry_family, entry_source_observation_id, entry_time_ms, prefix="Q10ENTRY:"
    )


def q10_outcome_record_id(entry_id: str) -> str:
    return _sha_identity(entry_id, Q10_OUTCOME_LABEL_DEFINITION_VERSION, prefix="Q10OUT:")


def _finite(value: object, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} numeric olmalıdır.")
    result = float(value)
    if not math.isfinite(result) or (positive and result <= 0.0):
        raise ValueError(f"{name} finite{' ve >0' if positive else ''} olmalıdır.")
    return result


def _timestamp(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise TypeError(f"{name} non-negative int olmalıdır.")
    return value


def _candle_raw_mapping(candle: Closed5mCandle) -> dict[str, object]:
    return {
        "openTimeMs": candle.open_time_ms,
        "closeTimeMs": candle.close_time_ms,
        "open": candle.open,
        "high": candle.high,
        "low": candle.low,
        "close": candle.close,
        "volume": candle.volume,
        "quoteVolume": candle.quote_volume,
        "tradeCount": candle.trade_count,
        "takerBuyBaseVolume": candle.taker_buy_base_volume,
        "takerBuyQuoteVolume": candle.taker_buy_quote_volume,
    }


def _universal_candle_raw(row: Mapping) -> dict[str, object] | None:
    bar = row.get("closed5mBar")
    if bar is None:
        return None
    return {
        "openTimeMs": bar["openTimeMs"], "closeTimeMs": bar["rawCloseTimeMs"],
        "open": bar["open"], "high": bar["high"], "low": bar["low"], "close": bar["close"],
        "volume": bar.get("volume"), "quoteVolume": bar.get("quoteVolume"),
        "tradeCount": bar.get("tradeCount"), "takerBuyBaseVolume": bar.get("takerBuyBaseVolume"),
        "takerBuyQuoteVolume": bar.get("takerBuyQuoteVolume"),
    }


def _raw_key(raw: Mapping | Sequence) -> tuple[str, int]:
    raise RuntimeError("_raw_key requires symbol context")


def _canonical_candle_tuple(candle: Closed5mCandle) -> tuple[object, ...]:
    return (
        candle.open_time_ms, candle.close_time_ms, candle.open, candle.high, candle.low, candle.close,
        candle.volume, candle.quote_volume, candle.trade_count,
        candle.taker_buy_base_volume, candle.taker_buy_quote_volume,
    )


class Q10FiveMinuteSource:
    """Callable Universal5m-first source with exact missing-tail fallback.

    A Universal scheduled boundary is authoritative even when its raw candle is
    missing; such a boundary is never silently refetched.  Only boundaries not
    covered by any Universal schedule may reach the existing Binance provider.
    """

    def __init__(self, run_dir: str | Path, fallback_provider: Micro5mProvider) -> None:
        self.root = Path(run_dir)
        self.fallback_provider = fallback_provider
        self.is_q10_canonical_source_adapter = True
        self.universal_rows, self.universal_summary = load_and_validate_universal_5m_outputs(self.root)
        self._covered: set[tuple[str, int]] = set()
        self._bars: dict[tuple[str, int], dict[str, object]] = {}
        self._fetched: dict[tuple[str, int], dict[str, object]] = {}
        self._attempted_uncovered: set[tuple[str, int]] = set()
        self.tail_request_count = 0
        self.universal_reused_bar_count = 0
        for row in self.universal_rows:
            symbol = str(row["symbol"])
            boundary = int(row["analysisTimeMs"])
            key = (symbol, boundary)
            self._covered.add(key)
            raw = _universal_candle_raw(row)
            if raw is None:
                continue
            candle = Closed5mCandle.from_raw(raw)
            previous = self._bars.get(key)
            value = _candle_raw_mapping(candle)
            if previous is not None and _canonical(previous) != _canonical(value):
                raise Q10ReversalNativeIntegrityError(f"Universal same market bar conflict: {key}")
            self._bars[key] = value

    @staticmethod
    def _expected_boundaries(start_time_ms: int, end_time_ms: int, as_of_time_ms: int) -> list[int]:
        start = int(start_time_ms)
        end = min(int(end_time_ms), int(as_of_time_ms))
        if end <= start:
            return []
        first = start + FIVE_MINUTES_MS
        return list(range(first, end + 1, FIVE_MINUTES_MS))

    @staticmethod
    def _coalesce(boundaries: Sequence[int]) -> list[tuple[int, int]]:
        if not boundaries:
            return []
        ordered = sorted(set(int(value) for value in boundaries))
        groups: list[tuple[int, int]] = []
        first = last = ordered[0]
        for value in ordered[1:]:
            if value == last + FIVE_MINUTES_MS:
                last = value
            else:
                groups.append((first - FIVE_MINUTES_MS, last))
                first = last = value
        groups.append((first - FIVE_MINUTES_MS, last))
        return groups

    def __call__(self, symbol: str, start_time_ms: int, end_time_ms: int, as_of_time_ms: int):
        expected = self._expected_boundaries(start_time_ms, end_time_ms, as_of_time_ms)
        missing_uncovered = [
            boundary for boundary in expected
            if (symbol, boundary) not in self._covered
            and (symbol, boundary) not in self._fetched
            and (symbol, boundary) not in self._attempted_uncovered
        ]
        for fetch_start, fetch_end in self._coalesce(missing_uncovered):
            attempted = [
                boundary for boundary in missing_uncovered
                if fetch_start < boundary <= fetch_end
            ]
            self._attempted_uncovered.update((symbol, boundary) for boundary in attempted)
            self.tail_request_count += 1
            raw_values = self.fallback_provider(symbol, fetch_start, fetch_end, as_of_time_ms)
            if not isinstance(raw_values, Sequence) or isinstance(raw_values, (str, bytes, bytearray)):
                raise Q10ReversalNativeIntegrityError("Q10 5m fallback provider sequence döndürmelidir.")
            for raw in raw_values:
                candle = Closed5mCandle.from_raw(raw)
                boundary = candle.close_boundary_ms
                key = (symbol, boundary)
                if boundary not in missing_uncovered:
                    continue
                value = _candle_raw_mapping(candle)
                previous = self._fetched.get(key)
                if previous is not None and _canonical(previous) != _canonical(value):
                    raise Q10ReversalNativeIntegrityError(f"Q10 fetched same bar conflict: {key}")
                self._fetched[key] = value
        output = []
        for boundary in expected:
            key = (symbol, boundary)
            value = self._bars.get(key)
            if value is not None:
                self.universal_reused_bar_count += 1
                output.append(copy.deepcopy(value))
                continue
            value = self._fetched.get(key)
            if value is not None:
                output.append(copy.deepcopy(value))
        return output

    def ensure_required_keys(self, required_keys: set[tuple[str, int]], *, as_of_time_ms: int) -> None:
        by_symbol: dict[str, list[int]] = defaultdict(list)
        for symbol, boundary in required_keys:
            by_symbol[str(symbol)].append(int(boundary))
        for symbol in sorted(by_symbol):
            uncovered = [
                boundary for boundary in sorted(set(by_symbol[symbol]))
                if (symbol, boundary) not in self._covered
                and (symbol, boundary) not in self._fetched
                and (symbol, boundary) not in self._attempted_uncovered
            ]
            for fetch_start, fetch_end in self._coalesce(uncovered):
                self(symbol, fetch_start, fetch_end, as_of_time_ms)

    def prepare_episode_windows(
        self, episode_windows: Sequence[tuple[str, int]], *, as_of_time_ms: int,
    ) -> None:
        """Union/coalesce legacy Q10 episode windows before any per-episode read."""
        required: set[tuple[str, int]] = set()
        for symbol, episode_time_ms in episode_windows:
            for boundary in range(
                int(episode_time_ms) + FIVE_MINUTES_MS,
                int(episode_time_ms)
                + REVERSAL_5M_RESEARCH_WINDOW_MINUTES * MINUTE_MS
                + 1,
                FIVE_MINUTES_MS,
            ):
                required.add((str(symbol), boundary))
        self.ensure_required_keys(required, as_of_time_ms=as_of_time_ms)

    def observed_universal_required_count(self, required_keys: set[tuple[str, int]]) -> int:
        return sum(1 for key in required_keys if key in self._bars)

    def fetched_rows(self, *, dataset_id: str, required_keys: set[tuple[str, int]] | None = None) -> list[dict]:
        """Persist one canonical schedule row per required uncovered boundary.

        Missing provider observations are explicit rows, not silent absence.
        Universal-covered boundaries never enter this tail artifact.
        """
        required = (
            set(self._attempted_uncovered)
            if required_keys is None else
            {key for key in required_keys if key not in self._covered and key in self._attempted_uncovered}
        )
        rows = []
        for symbol, boundary in sorted(required):
            raw = self._fetched.get((symbol, boundary))
            closed = None
            quality = UNAVAILABLE
            reason = "Q10_TAIL_5M_SOURCE_MISSING"
            if raw is not None:
                candle = Closed5mCandle.from_raw(raw)
                closed = {
                    "openTimeMs": candle.open_time_ms,
                    "rawCloseTimeMs": candle.close_time_ms,
                    "closeBoundaryMs": boundary,
                    "open": candle.open, "high": candle.high, "low": candle.low, "close": candle.close,
                    "volume": candle.volume, "quoteVolume": candle.quote_volume,
                    "tradeCount": candle.trade_count,
                    "takerBuyBaseVolume": candle.taker_buy_base_volume,
                    "takerBuyQuoteVolume": candle.taker_buy_quote_volume,
                }
                quality = COMPLETE
                reason = None
            row = {
                "schemaVersion": Q10_TAIL_SCHEMA_VERSION,
                "engineVersion": Q10_TAIL_ENGINE_VERSION,
                "q10TailBarId": q10_market_bar_id(dataset_id, symbol, boundary),
                "datasetId": dataset_id, "symbol": symbol,
                "closeBoundaryMs": boundary,
                "closed5mBar": closed,
                "priceQuality": quality,
                "missingReason": reason,
                "source": "BINANCE_FUTURES_KLINE_5M_UNCOVERED_Q10_TAIL",
            }
            validate_q10_tail_row(row)
            rows.append(row)
        return rows


def validate_q10_tail_row(row: Mapping) -> None:
    required = {
        "schemaVersion", "engineVersion", "q10TailBarId", "datasetId", "symbol",
        "closeBoundaryMs", "closed5mBar", "priceQuality", "missingReason", "source",
    }
    if not isinstance(row, Mapping) or set(row) != required:
        raise ValueError("Q10 tail row contract bozuk.")
    if row["schemaVersion"] != Q10_TAIL_SCHEMA_VERSION or row["engineVersion"] != Q10_TAIL_ENGINE_VERSION:
        raise ValueError("Q10 tail version contract bozuk.")
    for name in ("datasetId", "symbol", "q10TailBarId", "source"):
        if not isinstance(row[name], str) or not row[name]:
            raise ValueError(f"Q10 tail {name} non-empty olmalıdır.")
    boundary = _timestamp(row["closeBoundaryMs"], "closeBoundaryMs")
    closed = row["closed5mBar"]
    quality = row["priceQuality"]
    if closed is None:
        if quality != UNAVAILABLE or row["missingReason"] != "Q10_TAIL_5M_SOURCE_MISSING":
            raise ValueError("Q10 missing tail bar explicit UNAVAILABLE reason gerektirir.")
    else:
        if quality != COMPLETE or row["missingReason"] is not None:
            raise ValueError("Q10 observed tail bar COMPLETE/null reason gerektirir.")
        if not isinstance(closed, Mapping):
            raise TypeError("Q10 closed5mBar mapping olmalıdır.")
        required_bar = {
            "openTimeMs", "rawCloseTimeMs", "closeBoundaryMs", "open", "high", "low", "close",
            "volume", "quoteVolume", "tradeCount", "takerBuyBaseVolume", "takerBuyQuoteVolume",
        }
        if set(closed) != required_bar:
            raise ValueError("Q10 tail closed5mBar contract bozuk.")
        open_time = _timestamp(closed["openTimeMs"], "closed5mBar.openTimeMs")
        raw_close = _timestamp(closed["rawCloseTimeMs"], "closed5mBar.rawCloseTimeMs")
        if closed["closeBoundaryMs"] != boundary or boundary != open_time + FIVE_MINUTES_MS or raw_close not in {boundary - 1, boundary}:
            raise ValueError("Q10 tail 5m timestamp contract bozuk.")
        candle = Closed5mCandle.from_raw({
            "openTimeMs": open_time, "closeTimeMs": raw_close,
            "open": closed["open"], "high": closed["high"], "low": closed["low"], "close": closed["close"],
            "volume": closed["volume"], "quoteVolume": closed["quoteVolume"], "tradeCount": closed["tradeCount"],
            "takerBuyBaseVolume": closed["takerBuyBaseVolume"], "takerBuyQuoteVolume": closed["takerBuyQuoteVolume"],
        })
        if candle.close_boundary_ms != boundary:
            raise ValueError("Q10 tail normalized boundary mismatch.")
    if row["q10TailBarId"] != q10_market_bar_id(row["datasetId"], row["symbol"], boundary):
        raise ValueError("Q10 tail identity mismatch.")


class Q10TailStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path, key_field="q10TailBarId", validator=validate_q10_tail_row)


def _forbidden_paths(value, path: str = "$") -> tuple[str, ...]:
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            normalized = str(key).casefold().replace("_", "")
            if any(normalized.startswith(prefix) for prefix in _Q10_FORBIDDEN_PREFIXES):
                found.append(child_path)
            found.extend(_forbidden_paths(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(_forbidden_paths(child, f"{path}[{index}]"))
    return tuple(found)


def _geometry(bar: Mapping | None, entry_price: float | None) -> tuple[dict | None, str, list[str]]:
    if bar is None or entry_price is None:
        return None, UNAVAILABLE, ["ENTRY_5M_BAR_UNAVAILABLE"]
    price = _finite(entry_price, "entryPrice", positive=True)
    open_value = _finite(bar["open"], "entry5m.open", positive=True)
    high = _finite(bar["high"], "entry5m.high", positive=True)
    low = _finite(bar["low"], "entry5m.low", positive=True)
    close = _finite(bar["close"], "entry5m.close", positive=True)
    range_abs = high - low
    body_abs = abs(close - open_value)
    upper = high - max(open_value, close)
    lower = min(open_value, close) - low
    result = {
        "rangeAbs": range_abs,
        "bodyAbs": body_abs,
        "bodyPct": 100.0 * body_abs / price,
        "upperWickAbs": upper,
        "lowerWickAbs": lower,
        "entry5mUpperWickPct": 100.0 * upper / price,
        "entry5mLowerWickPct": 100.0 * lower / price,
        "entry5mRangePct": 100.0 * range_abs / price,
        "upperWickPctOfRange": None,
        "lowerWickPctOfRange": None,
        "entry5mCloseLocation": None,
    }
    if range_abs <= 0.0:
        return result, PARTIAL, ["ZERO_RANGE"]
    result["upperWickPctOfRange"] = 100.0 * upper / range_abs
    result["lowerWickPctOfRange"] = 100.0 * lower / range_abs
    result["entry5mCloseLocation"] = (close - low) / range_abs
    return result, COMPLETE, []


def _source_pool(universal_rows: Sequence[Mapping], tail_rows: Sequence[Mapping]) -> tuple[dict, set]:
    pool: dict[tuple[str, int], dict] = {}
    covered: set[tuple[str, int]] = set()
    for row in universal_rows:
        symbol = str(row["symbol"])
        boundary = int(row["analysisTimeMs"])
        key = (symbol, boundary)
        covered.add(key)
        raw = _universal_candle_raw(row)
        if raw is None:
            continue
        candle = Closed5mCandle.from_raw(raw)
        value = _candle_raw_mapping(candle)
        previous = pool.get(key)
        if previous is not None and _canonical(previous) != _canonical(value):
            raise Q10ReversalNativeIntegrityError(f"Universal market bar conflict: {key}")
        pool[key] = value
    for row in tail_rows:
        validate_q10_tail_row(row)
        key = (str(row["symbol"]), int(row["closeBoundaryMs"]))
        if key in covered:
            raise Q10ReversalNativeIntegrityError("Q10 tail Universal-covered boundary duplicate edemez.")
        closed = row["closed5mBar"]
        if closed is None:
            continue
        raw = {
            "openTimeMs": closed["openTimeMs"], "closeTimeMs": closed["rawCloseTimeMs"],
            "open": closed["open"], "high": closed["high"], "low": closed["low"], "close": closed["close"],
            "volume": closed["volume"], "quoteVolume": closed["quoteVolume"], "tradeCount": closed["tradeCount"],
            "takerBuyBaseVolume": closed["takerBuyBaseVolume"], "takerBuyQuoteVolume": closed["takerBuyQuoteVolume"],
        }
        previous = pool.get(key)
        if previous is not None and _canonical(previous) != _canonical(raw):
            raise Q10ReversalNativeIntegrityError(f"Q10 tail market bar conflict: {key}")
        pool[key] = raw
    return pool, covered


def _load_v02_authority(root: Path, stage4_rows: Sequence[Mapping]) -> list[dict]:
    expected = build_v02_reversal_path(stage4_rows)
    path = root / V02_PATH_FILENAME
    if not artifact_exists(path):
        raise Q10ReversalNativeIntegrityError("Q10 native requires durable V0.2 artifact.")
    actual: list[dict] = []
    with open_artifact_text(path) as handle:
        for line_number, raw in enumerate(handle, 1):
            if not raw.strip():
                raise Q10ReversalNativeIntegrityError(f"V0.2 row {line_number} blank.")
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise Q10ReversalNativeIntegrityError("V0.2 durable row dict olmalıdır.")
            actual.append(value)
    if [_canonical(row) for row in actual] != [_canonical(row) for row in expected]:
        raise Q10ReversalNativeIntegrityError("Q10 V0.2 durable artifact source replay ile uyuşmuyor.")
    return actual


def _group_by_lifecycle(rows: Sequence[Mapping]) -> dict[str, list[Mapping]]:
    result: dict[str, list[Mapping]] = defaultdict(list)
    for row in rows:
        result[str(row["lifecycleId"])].append(row)
    for values in result.values():
        values.sort(key=lambda item: int(item["analysisTimeMs"]))
    return dict(result)


def _latest(rows: Sequence[Mapping], cutoff: int) -> Mapping | None:
    eligible = [row for row in rows if int(row["analysisTimeMs"]) <= cutoff]
    return max(eligible, key=lambda row: int(row["analysisTimeMs"])) if eligible else None


def _market_bar_projection(dataset_id: str, symbol: str, boundary: int, raw: Mapping | None) -> dict | None:
    if raw is None:
        return None
    candle = Closed5mCandle.from_raw(raw)
    if candle.close_boundary_ms != boundary:
        raise Q10ReversalNativeIntegrityError("Q10 market bar requested boundary mismatch.")
    return {
        "sourceObservationId": q10_market_bar_id(dataset_id, symbol, boundary),
        "sourceResolution": "5m",
        "openTimeMs": candle.open_time_ms,
        "rawCloseTimeMs": candle.close_time_ms,
        "closeBoundaryMs": boundary,
        "open": candle.open, "high": candle.high, "low": candle.low, "close": candle.close,
        "volume": candle.volume, "quoteVolume": candle.quote_volume,
        "tradeCount": candle.trade_count,
        "takerBuyBaseVolume": candle.taker_buy_base_volume,
        "takerBuyQuoteVolume": candle.taker_buy_quote_volume,
    }


def _episode_rows(v02_rows: Sequence[Mapping]) -> list[tuple[Mapping, list[Mapping]]]:
    grouped = _group_by_lifecycle(v02_rows)
    episodes: list[tuple[Mapping, list[Mapping]]] = []
    for lifecycle_rows in grouped.values():
        for row in lifecycle_rows:
            bridge = row["microReversalV02"]
            if bridge.get("decelerationStarted") is not True:
                continue
            episode = int(bridge["episodeTimeMs"])
            related = [
                item for item in lifecycle_rows
                if item["microReversalV02"].get("episodeTimeMs") == episode
                and int(item["analysisTimeMs"]) >= episode
            ]
            episodes.append((row, related))
    return sorted(episodes, key=lambda pair: (str(pair[0]["lifecycleId"]), int(pair[0]["analysisTimeMs"])))


def _front_run_scan_contract(
    *, episode: int, long_entry_time_ms: int, lifecycle_v02_rows: Sequence[Mapping],
) -> dict[str, object]:
    """Freeze the native no-stall FRONT_RUN scan clock from existing Q10 sources.

    The existing 5m recorder starts strictly after DECELERATION and records the
    first closed interval [episode, episode+5m), so the first eligible close is
    episode+5m.  The hard research window is the existing 240-minute reversal
    5m window.  Applicability may end earlier when the authoritative 15m V0.2
    state leaves DECELERATION.  A missing/partial required 15m state makes the
    later scan unresolved rather than negative.
    """
    evaluation_start = int(episode)
    evaluation_end = evaluation_start + REVERSAL_5M_RESEARCH_WINDOW_MINUTES * MINUTE_MS
    first_eligible = evaluation_start + FIVE_MINUTES_MS
    by_time = {int(row["analysisTimeMs"]): row for row in lifecycle_v02_rows}
    expected: list[int] = []
    applicability_ended_at: int | None = None
    unresolved_at: int | None = None
    terminal_reason = "FROZEN_240M_SCAN_COMPLETE"
    for boundary in range(first_eligible, evaluation_end + 1, FIVE_MINUTES_MS):
        source_15m = (
            long_entry_time_ms
            + ((boundary - long_entry_time_ms) // (15 * MINUTE_MS)) * (15 * MINUTE_MS)
        )
        v02 = by_time.get(source_15m)
        if v02 is None or v02["microReversalV02"].get("dataQuality") != COMPLETE:
            unresolved_at = boundary
            terminal_reason = "V02_STATE_PREFIX_GAP"
            break
        if v02["microReversalV02"].get("state") != DECELERATION:
            applicability_ended_at = boundary
            terminal_reason = "V02_STATE_LEFT_DECELERATION"
            break
        expected.append(boundary)
    return {
        "frontRunEvaluationStartMs": evaluation_start,
        "frontRunEvaluationEndMs": evaluation_end,
        "firstEligible5mCloseBoundaryMs": first_eligible,
        "expected5mCloseBoundariesMs": expected,
        "applicabilityEndedAtMs": applicability_ended_at,
        "unresolvedAtMs": unresolved_at,
        "scanTerminalReason": terminal_reason,
        "scanWindowMinutes": REVERSAL_5M_RESEARCH_WINDOW_MINUTES,
    }


def _front_run_projection(
    *, dataset_id: str, decel_row: Mapping, lifecycle_v02_rows: Sequence[Mapping],
    source_pool: Mapping[tuple[str, int], Mapping], long_entry_time_ms: int,
) -> dict[str, object]:
    bridge = decel_row["microReversalV02"]
    episode = int(bridge["episodeTimeMs"])
    symbol = str(decel_row["symbol"])
    lifecycle_id = str(decel_row["lifecycleId"])
    contract = _front_run_scan_contract(
        episode=episode, long_entry_time_ms=long_entry_time_ms,
        lifecycle_v02_rows=lifecycle_v02_rows,
    )
    state = MicroReversalWatchState.from_event(MicroReversalDecelerationEvent(
        lifecycle_id=lifecycle_id, symbol=symbol, episode_time_ms=episode,
        deceleration_price=float(bridge["analysisPrice"]),
        original_long_entry_price=float(bridge["originalLongEntryPrice"]),
        running_peak_price_at_activation=float(bridge["runningPeakPrice"]),
        running_peak_return_pct_at_activation=float(bridge["runningPeakReturnPct"]),
        running_peak_observed_at_ms=int(bridge["runningPeakObservedAtMs"]),
    ))
    evaluated: list[int] = []
    resolved_through = episode
    base = {
        **contract,
        "sourceResolution": "5m",
        "evaluated5mCloseBoundariesMs": evaluated,
        "frontRunResolvedThroughMs": resolved_through,
    }
    for boundary in contract["expected5mCloseBoundariesMs"]:
        raw = source_pool.get((symbol, int(boundary)))
        if raw is None:
            return {
                **base, "status": NOT_EVALUABLE, "firstObservedAtMs": None,
                "sourceObservationId": None, "quality": PARTIAL,
                "reason": "FRONT_RUN_5M_PREFIX_GAP",
                "unresolvedAtMs": int(boundary),
                "scanTerminalReason": "FRONT_RUN_5M_PREFIX_GAP",
                "evaluated5mCloseBoundariesMs": list(evaluated),
                "frontRunResolvedThroughMs": resolved_through,
                "entryPrice": None, "givebackPctPoints": None,
                "givebackFraction": None, "runningPeakPrice": None,
                "runningPeakReturnPct": None,
            }
        candle = Closed5mCandle.from_raw(raw)
        state.latest_v02_state = DECELERATION
        # A2: one shared frozen primitive owns running peak/current-return/giveback math.
        causal = _build_path_row(state, candle, None)
        evaluated.append(int(boundary))
        resolved_through = int(boundary)
        if qualifies_front_run_no_stall(causal):
            return {
                **base, "status": TRIGGERED, "firstObservedAtMs": int(boundary),
                "sourceObservationId": q10_market_bar_id(dataset_id, symbol, int(boundary)),
                "quality": COMPLETE, "reason": "FROZEN_NO_STALL_FRONT_RUN",
                "evaluated5mCloseBoundariesMs": list(evaluated),
                "frontRunResolvedThroughMs": resolved_through,
                "entryPrice": float(causal["currentPrice"]),
                "givebackPctPoints": float(causal["givebackPctPoints"]),
                "givebackFraction": None if causal["givebackFraction"] is None else float(causal["givebackFraction"]),
                "runningPeakPrice": float(causal["microRunningPeakPrice"]),
                "runningPeakReturnPct": float(causal["microRunningPeakReturnPct"]),
            }
    if contract["unresolvedAtMs"] is not None:
        return {
            **base, "status": NOT_EVALUABLE, "firstObservedAtMs": None,
            "sourceObservationId": None, "quality": PARTIAL,
            "reason": str(contract["scanTerminalReason"]),
            "evaluated5mCloseBoundariesMs": list(evaluated),
            "frontRunResolvedThroughMs": resolved_through,
            "entryPrice": None, "givebackPctPoints": None,
            "givebackFraction": None, "runningPeakPrice": None,
            "runningPeakReturnPct": None,
        }
    return {
        **base, "status": NOT_TRIGGERED, "firstObservedAtMs": None,
        "sourceObservationId": None, "quality": COMPLETE,
        "reason": "FULL_APPLICABLE_SCAN_COMPLETE_NO_TRIGGER",
        "evaluated5mCloseBoundariesMs": list(evaluated),
        "frontRunResolvedThroughMs": resolved_through,
        "entryPrice": None, "givebackPctPoints": None,
        "givebackFraction": None, "runningPeakPrice": None,
        "runningPeakReturnPct": None,
    }


def _fast_giveback_projection(*, episode: int, lifecycle_rows: Sequence[Mapping], long_entry_time_ms: int) -> dict[str, object]:
    for row in lifecycle_rows:
        bridge = row["microReversalV02"]
        if bridge.get("episodeTimeMs") == episode and bridge.get("fastGiveback") is True:
            return {
                "status": TRIGGERED, "firstObservedAtMs": int(bridge["fastGivebackTimeMs"]),
                "sourceResolution": "15m", "sourceObservationId": row["pathSnapshotId"],
                "quality": COMPLETE, "reason": "FROZEN_V02_FAST_GIVEBACK",
                "entryPrice": float(bridge["fastGivebackEntryPrice"]),
            }
    by_time = {int(row["analysisTimeMs"]): row for row in lifecycle_rows}
    max_boundary = long_entry_time_ms + UNIVERSAL_5M_HORIZON_MINUTES * MINUTE_MS
    for boundary in range(episode, max_boundary + 1, 15 * MINUTE_MS):
        row = by_time.get(boundary)
        if row is None or row["microReversalV02"].get("dataQuality") != COMPLETE:
            return {
                "status": NOT_EVALUABLE, "firstObservedAtMs": None,
                "sourceResolution": "15m", "sourceObservationId": None,
                "quality": PARTIAL, "reason": "FAST_GIVEBACK_15M_PREFIX_GAP", "entryPrice": None,
            }
        bridge = row["microReversalV02"]
        state = bridge.get("state")
        # GIVEBACK without fast flag or a new episode/reset makes this episode's
        # FAST_GIVEBACK future impossible under frozen V0.2 semantics.
        if boundary > episode and (
            bridge.get("episodeTimeMs") != episode
            or state in {"GIVEBACK", "BREAKDOWN", "REVERSAL_IMPULSE", "EXPANSION", "FAILED", "RECOVERY"}
        ):
            return {
                "status": NOT_TRIGGERED, "firstObservedAtMs": None,
                "sourceResolution": "15m", "sourceObservationId": None,
                "quality": COMPLETE, "reason": "V02_EPISODE_COMPLETE_NO_FAST_GIVEBACK", "entryPrice": None,
            }
    return {
        "status": NOT_TRIGGERED, "firstObservedAtMs": None,
        "sourceResolution": "15m", "sourceObservationId": None,
        "quality": COMPLETE, "reason": "TRACK_END_COMPLETE_NO_FAST_GIVEBACK", "entryPrice": None,
    }


def _chosen_entry(dataset_id: str, episode_id: str, front_run: Mapping, fast: Mapping) -> dict[str, object]:
    fr_status, fg_status = front_run["status"], fast["status"]
    fr_time = front_run.get("firstObservedAtMs") if fr_status == TRIGGERED else None
    fg_time = fast.get("firstObservedAtMs") if fg_status == TRIGGERED else None
    if fr_status == NOT_EVALUABLE:
        unresolved_at = front_run.get("unresolvedAtMs")
        # Frozen selection only asks whether a FRONT_RUN strictly precedes the
        # 15m fallback.  A gap at/after an already observed fallback cannot
        # retroactively create a strictly earlier FRONT_RUN; an earlier gap can.
        if not (
            fg_time is not None
            and unresolved_at is not None
            and int(unresolved_at) >= int(fg_time)
        ):
            return {"status": UNRESOLVED, "entryFamily": None, "q10EntryId": None, "decisionTimeMs": None,
                    "entryTimeMs": None, "entryPrice": None, "entrySourceObservationId": None,
                    "entrySourceResolution": None, "featureCutoffTimeMs": None,
                    "reason": "FRONT_RUN_ORDERING_UNRESOLVED"}
    family = None
    source_id = None
    resolution = None
    time_ms = None
    price = None
    reason = None
    if fr_time is not None and (fg_time is None or int(fr_time) < int(fg_time)):
        family, source_id, resolution, time_ms, price = FRONT_RUN, front_run["sourceObservationId"], "5m", int(fr_time), float(front_run["entryPrice"])
        reason = "FRONT_RUN_STRICTLY_LEADS_FALLBACK"
    elif fg_time is not None:
        family, source_id, resolution, time_ms, price = FAST_GIVEBACK, fast["sourceObservationId"], "15m", int(fg_time), float(fast["entryPrice"])
        reason = "V02_FALLBACK_SAME_OR_EARLIER"
    elif fr_time is not None:
        family, source_id, resolution, time_ms, price = FRONT_RUN, front_run["sourceObservationId"], "5m", int(fr_time), float(front_run["entryPrice"])
        reason = "FRONT_RUN_ONLY"
    else:
        if fg_status == NOT_EVALUABLE:
            return {"status": UNRESOLVED, "entryFamily": None, "q10EntryId": None, "decisionTimeMs": None,
                    "entryTimeMs": None, "entryPrice": None, "entrySourceObservationId": None,
                    "entrySourceResolution": None, "featureCutoffTimeMs": None,
                    "reason": "FAST_GIVEBACK_EVALUATION_UNRESOLVED"}
        return {"status": NO_ENTRY, "entryFamily": None, "q10EntryId": None, "decisionTimeMs": None,
                "entryTimeMs": None, "entryPrice": None, "entrySourceObservationId": None,
                "entrySourceResolution": None, "featureCutoffTimeMs": None,
                "reason": "NO_FROZEN_REVERSAL_ENTRY_TRIGGER"}
    entry_id = q10_entry_id(episode_id, family, str(source_id), int(time_ms))
    return {
        "status": RESOLVED, "entryFamily": family, "q10EntryId": entry_id,
        "decisionTimeMs": int(time_ms), "entryTimeMs": int(time_ms), "entryPrice": float(price),
        "entrySourceObservationId": str(source_id), "entrySourceResolution": resolution,
        "featureCutoffTimeMs": int(time_ms), "reason": reason,
    }


def _individual_entry(dataset_id: str, episode_id: str, family: str, trigger: Mapping) -> dict | None:
    if trigger.get("status") != TRIGGERED:
        return None
    time_ms = int(trigger["firstObservedAtMs"])
    source_id = str(trigger["sourceObservationId"])
    return {
        "q10EntryId": q10_entry_id(episode_id, family, source_id, time_ms),
        "entryFamily": family, "entryTimeMs": time_ms, "entryPrice": float(trigger["entryPrice"]),
        "entrySourceObservationId": source_id,
        "entrySourceResolution": str(trigger["sourceResolution"]),
    }


def _entry_context(
    *, dataset_id: str, lifecycle_id: str, symbol: str, chosen: Mapping,
    stage4_rows: Sequence[Mapping], stage5_rows: Sequence[Mapping], universal_rows: Sequence[Mapping],
    market_context_rows: Sequence[Mapping], source_pool: Mapping[tuple[str, int], Mapping],
) -> tuple[dict | None, dict | None, dict | None, dict | None, dict | None, dict[str, str], list[str]]:
    if chosen.get("status") != RESOLVED:
        qualities = {"entry5m": UNAVAILABLE, "geometry": UNAVAILABLE, "flow": UNAVAILABLE, "oi": UNAVAILABLE, "marketPhase": UNAVAILABLE, "marketContext": UNAVAILABLE}
        return None, None, None, None, None, qualities, ["CHOSEN_ENTRY_NOT_RESOLVED"]
    cutoff = int(chosen["featureCutoffTimeMs"])
    raw = source_pool.get((symbol, cutoff))
    entry_bar = _market_bar_projection(dataset_id, symbol, cutoff, raw)
    geometry, geometry_quality, geometry_reasons = _geometry(entry_bar, chosen["entryPrice"])
    if chosen["entryFamily"] == FAST_GIVEBACK and entry_bar is not None:
        if not math.isclose(float(entry_bar["close"]), float(chosen["entryPrice"]), rel_tol=0.0, abs_tol=1e-9):
            raise Q10ReversalNativeIntegrityError("FAST_GIVEBACK entry5m close/entryPrice mismatch.")
    stage5 = _latest(stage5_rows, cutoff)
    phase_context = None
    phase_quality = UNAVAILABLE
    if stage5 is not None:
        phase = stage5.get("temporalMarketPhase")
        if isinstance(phase, Mapping):
            phase_context = {
                "marketPhase": phase.get("phase"),
                "marketPhaseSourceAnalysisTimeMs": int(stage5["analysisTimeMs"]),
                "marketPhaseAgeMinutes": (cutoff - int(stage5["analysisTimeMs"])) / MINUTE_MS,
                "marketPhaseQuality": phase.get("quality"),
                "marketPhaseHistoryComplete": phase.get("marketPhaseHistoryComplete"),
            }
            if phase_context["marketPhaseSourceAnalysisTimeMs"] > cutoff:
                raise Q10ReversalNativeIntegrityError("Q10 MarketPhase source future.")
            phase_quality = COMPLETE if phase.get("quality") == COMPLETE else PARTIAL
    context = latest_market_context_at_or_before(cutoff, market_context_rows, dataset_id=dataset_id)
    market_context = None
    context_quality = UNAVAILABLE
    if context is not None:
        source_context_quality = context.get("dataQuality")
        if source_context_quality is None:
            source_context_quality = context.get("quality")
        if source_context_quality not in {COMPLETE, PARTIAL, UNAVAILABLE}:
            raise Q10ReversalNativeIntegrityError("Q10 canonical market-context quality invalid.")
        market_context = {
            "marketContextRowId": context.get("marketContextRowId"),
            "marketContextSourceAnalysisTimeMs": context["marketContextSourceAnalysisTimeMs"],
            "marketContextAgeMinutes": context["marketContextAgeMinutes"],
            "marketContextQuality": source_context_quality,
        }
        if int(market_context["marketContextSourceAnalysisTimeMs"]) > cutoff:
            raise Q10ReversalNativeIntegrityError("Q10 market-context source future.")
        context_quality = source_context_quality
    universal = _latest(universal_rows, cutoff)
    oi_context = None
    oi_quality = UNAVAILABLE
    if universal is not None:
        latest15 = universal.get("latestKnown15mContext") or {}
        observed = latest15.get("oiObservedAtMs")
        value = latest15.get("openInterestValueLatest")
        quality = (universal.get("qualityByFamily") or {}).get("oi", UNAVAILABLE)
        if observed is not None and int(observed) > cutoff:
            raise Q10ReversalNativeIntegrityError("Q10 OI source future.")
        oi_context = {
            "oiValueLatest": value,
            "oiObservedAtMs": observed,
            "oiAgeMinutes": None if observed is None else (cutoff - int(observed)) / MINUTE_MS,
            "oiQuality": quality,
            "sourceUniversal5mAnalysisTimeMs": int(universal["analysisTimeMs"]),
        }
        oi_quality = quality if quality in {COMPLETE, PARTIAL, UNAVAILABLE} else UNAVAILABLE
    stage4 = _latest(stage4_rows, cutoff)
    causal_15m = None
    if stage4 is not None:
        features = stage4.get("features") or {}
        causal_15m = {
            "sourceAnalysisTimeMs": int(stage4["analysisTimeMs"]),
            "sourcePathSnapshotId": stage4["pathSnapshotId"],
            "priceChange1hPct": features.get("priceChange1hPct"),
            "normalizedMove1h": features.get("normalizedMove1h"),
            "relativeVolume15m": features.get("relativeVolume15m"),
            "openInterestChange1hPct": features.get("openInterestChange1hPct"),
            "takerBuyShare1hPct": features.get("takerBuyShare1hPct"),
            "retestCount": features.get("retestCount"),
        }
    flow_quality = UNAVAILABLE
    if entry_bar is not None:
        quote_volume = entry_bar.get("quoteVolume")
        taker_quote = entry_bar.get("takerBuyQuoteVolume")
        flow_quality = COMPLETE if quote_volume is not None and taker_quote is not None else PARTIAL
    qualities = {
        "entry5m": COMPLETE if entry_bar is not None else UNAVAILABLE,
        "geometry": geometry_quality,
        "flow": flow_quality,
        "oi": oi_quality,
        "marketPhase": phase_quality,
        "marketContext": context_quality,
    }
    reasons = list(geometry_reasons)
    if entry_bar is None:
        reasons.append("ENTRY_5M_BAR_UNAVAILABLE")
    if flow_quality != COMPLETE:
        reasons.append(f"FLOW_{flow_quality}")
    if oi_quality != COMPLETE:
        reasons.append(f"OI_{oi_quality}")
    if phase_quality != COMPLETE:
        reasons.append(f"MARKET_PHASE_{phase_quality}")
    if context_quality != COMPLETE:
        reasons.append(f"MARKET_CONTEXT_{context_quality}")
    return entry_bar, geometry, oi_context, phase_context, market_context, qualities, sorted(set(reasons))


def _deceleration_context(decel_row: Mapping, stage4_by_time: Mapping[int, Mapping]) -> dict[str, object]:
    bridge = decel_row["microReversalV02"]
    source = stage4_by_time.get(int(decel_row["analysisTimeMs"]))
    features = source.get("features") if isinstance(source, Mapping) else {}
    return {
        "sourceAnalysisTimeMs": int(decel_row["analysisTimeMs"]),
        "sourcePathSnapshotId": decel_row["pathSnapshotId"],
        "momentumDelta30m": bridge.get("rolling1hMomentumDelta30mPctPoints"),
        "normalizedMoveDelta30m": bridge.get("normalizedMoveDelta30m"),
        "oiDelta30m": bridge.get("oiDelta30m"),
        "rvolDelta30m": bridge.get("rvolDelta30m"),
        "runningPeakReturnPct": bridge.get("runningPeakReturnPct"),
        "currentReturnPct": bridge.get("currentReturnPct"),
        "givebackPctPoints": bridge.get("givebackPctPoints"),
        "givebackFraction": bridge.get("givebackFraction"),
        "priceChange1hPct": features.get("priceChange1hPct") if isinstance(features, Mapping) else None,
        "normalizedMove1h": features.get("normalizedMove1h") if isinstance(features, Mapping) else None,
        "relativeVolume15m": features.get("relativeVolume15m") if isinstance(features, Mapping) else None,
        "openInterestChange1hPct": features.get("openInterestChange1hPct") if isinstance(features, Mapping) else None,
        "takerBuyShare1hPct": features.get("takerBuyShare1hPct") if isinstance(features, Mapping) else None,
        "retestCount": features.get("retestCount") if isinstance(features, Mapping) else None,
    }


def _expansion_projection(lifecycle_rows: Sequence[Mapping], episode_time: int) -> dict[str, object]:
    candidates = [
        row for row in lifecycle_rows if int(row["analysisTimeMs"]) <= episode_time
        and EXPANSION in (row["microReversalV02"].get("stateEvents") or [])
    ]
    if not candidates:
        return {"status": NOT_EVALUABLE, "firstObservedAtMs": None, "sourceObservationId": None,
                "sourceResolution": "15m", "quality": PARTIAL, "reason": "EXPANSION_SOURCE_UNRESOLVED"}
    row = candidates[-1]
    return {"status": TRIGGERED, "firstObservedAtMs": int(row["analysisTimeMs"]),
            "sourceObservationId": row["pathSnapshotId"], "sourceResolution": "15m",
            "quality": COMPLETE, "reason": "FROZEN_V02_EXPANSION"}


def _build_causal_rows(
    *, dataset_id: str, stage4_rows: Sequence[Mapping], v02_rows: Sequence[Mapping],
    universal_rows: Sequence[Mapping], stage5_rows: Sequence[Mapping], market_context_rows: Sequence[Mapping],
    tail_rows: Sequence[Mapping], source_hashes: Mapping[str, str],
) -> list[dict]:
    pool, _covered = _source_pool(universal_rows, tail_rows)
    v02_groups = _group_by_lifecycle(v02_rows)
    stage4_groups = _group_by_lifecycle(stage4_rows)
    stage5_groups = _group_by_lifecycle(stage5_rows)
    universal_groups = _group_by_lifecycle(universal_rows)
    output: list[dict] = []
    for decel_row, related in _episode_rows(v02_rows):
        lifecycle_id = str(decel_row["lifecycleId"])
        symbol = str(decel_row["symbol"])
        bridge = decel_row["microReversalV02"]
        episode = int(bridge["episodeTimeMs"])
        lifecycle_stage4 = stage4_groups[lifecycle_id]
        first_stage4 = min(lifecycle_stage4, key=lambda row: int(row["analysisTimeMs"]))
        long_entry_time = int(first_stage4["entryTimeMs"])
        long_entry_price = float(first_stage4["entryPrice"])
        episode_id = q10_episode_id(dataset_id, lifecycle_id, episode)
        expansion = _expansion_projection(v02_groups[lifecycle_id], episode)
        deceleration = {
            "status": TRIGGERED, "firstObservedAtMs": episode,
            "sourceObservationId": decel_row["pathSnapshotId"], "sourceResolution": "15m",
            "quality": COMPLETE if bridge.get("dataQuality") == COMPLETE else PARTIAL,
            "reason": "FROZEN_V02_DECELERATION",
        }
        front_run = _front_run_projection(
            dataset_id=dataset_id, decel_row=decel_row,
            lifecycle_v02_rows=v02_groups[lifecycle_id], source_pool=pool,
            long_entry_time_ms=long_entry_time,
        )
        fast = _fast_giveback_projection(episode=episode, lifecycle_rows=v02_groups[lifecycle_id], long_entry_time_ms=long_entry_time)
        chosen = _chosen_entry(dataset_id, episode_id, front_run, fast)
        front_entry = _individual_entry(dataset_id, episode_id, FRONT_RUN, front_run)
        fast_entry = _individual_entry(dataset_id, episode_id, FAST_GIVEBACK, fast)
        entry_bar, geometry, oi_context, phase_context, market_context, entry_qualities, reasons = _entry_context(
            dataset_id=dataset_id, lifecycle_id=lifecycle_id, symbol=symbol, chosen=chosen,
            stage4_rows=lifecycle_stage4, stage5_rows=stage5_groups.get(lifecycle_id, []),
            universal_rows=universal_groups.get(lifecycle_id, []), market_context_rows=market_context_rows,
            source_pool=pool,
        )
        stage4_by_time = {int(row["analysisTimeMs"]): row for row in lifecycle_stage4}
        quality_by_family = {
            "expansion": expansion["quality"], "deceleration": deceleration["quality"],
            "frontRun": front_run["quality"], "fastGiveback": fast["quality"],
            "chosenEntry": COMPLETE if chosen["status"] in {RESOLVED, NO_ENTRY} else PARTIAL,
            **entry_qualities,
        }
        row = {
            "schemaVersion": Q10_CAUSAL_SCHEMA_VERSION,
            "engineVersion": Q10_CAUSAL_ENGINE_VERSION,
            "q10EpisodeId": episode_id, "datasetId": dataset_id,
            "lifecycleId": lifecycle_id, "symbol": symbol,
            "longEntryTimeMs": long_entry_time, "longEntryPrice": long_entry_price,
            "episodeTimeMs": episode,
            "expansion": expansion, "deceleration": deceleration,
            "frontRun": front_run, "fastGiveback": fast,
            "frontRunEntry": front_entry, "fastGivebackEntry": fast_entry,
            "chosenEntry": chosen,
            "decelerationContext": _deceleration_context(decel_row, stage4_by_time),
            "entry5mBar": entry_bar, "entry5mGeometry": geometry,
            "oiContext": oi_context, "marketPhaseContext": phase_context,
            "marketContext": market_context,
            "qualityByFamily": quality_by_family,
            "qualityReasons": reasons,
            "missingFeatures": sorted({
                name for name, value in (
                    ("entry5mBar", entry_bar), ("entry5mGeometry", geometry),
                    ("oiContext", oi_context), ("marketPhaseContext", phase_context),
                    ("marketContext", market_context),
                ) if value is None
            }),
            "sourceStage4ArtifactSha256": source_hashes["stage4"],
            "sourceV02ArtifactSha256": source_hashes["v02"],
            "sourceUniversal5mArtifactSha256": source_hashes["universal"],
            "sourceQ10Tail5mArtifactSha256": source_hashes["tail"],
            "sourceStage5ArtifactSha256": source_hashes["stage5"],
            "sourceMarketContextArtifactSha256": source_hashes["marketContext"],
            "deferredProvenance": {"genesis": "DEFER_TO_PHASE_8", "supportResistance": "DEFER_TO_PHASE_8"},
        }
        validate_q10_causal_row(row)
        output.append(row)
    return sorted(output, key=lambda row: (str(row["lifecycleId"]), int(row["episodeTimeMs"])))


def validate_q10_causal_row(row: Mapping) -> None:
    required = {
        "schemaVersion", "engineVersion", "q10EpisodeId", "datasetId", "lifecycleId", "symbol",
        "longEntryTimeMs", "longEntryPrice", "episodeTimeMs", "expansion", "deceleration",
        "frontRun", "fastGiveback", "frontRunEntry", "fastGivebackEntry", "chosenEntry",
        "decelerationContext", "entry5mBar", "entry5mGeometry", "oiContext", "marketPhaseContext",
        "marketContext", "qualityByFamily", "qualityReasons", "missingFeatures",
        "sourceStage4ArtifactSha256", "sourceV02ArtifactSha256", "sourceUniversal5mArtifactSha256",
        "sourceQ10Tail5mArtifactSha256", "sourceStage5ArtifactSha256", "sourceMarketContextArtifactSha256",
        "deferredProvenance",
    }
    if not isinstance(row, Mapping) or set(row) != required:
        raise ValueError("Q10 causal row contract bozuk.")
    if row["schemaVersion"] != Q10_CAUSAL_SCHEMA_VERSION or row["engineVersion"] != Q10_CAUSAL_ENGINE_VERSION:
        raise ValueError("Q10 causal version contract bozuk.")
    for name in ("q10EpisodeId", "datasetId", "lifecycleId", "symbol"):
        if not isinstance(row[name], str) or not row[name]:
            raise ValueError(f"Q10 causal {name} non-empty olmalıdır.")
    episode = _timestamp(row["episodeTimeMs"], "episodeTimeMs")
    if row["q10EpisodeId"] != q10_episode_id(row["datasetId"], row["lifecycleId"], episode):
        raise ValueError("Q10 episode identity mismatch.")
    entry_time = _timestamp(row["longEntryTimeMs"], "longEntryTimeMs")
    _finite(row["longEntryPrice"], "longEntryPrice", positive=True)
    if episode < entry_time or (episode - entry_time) % (15 * MINUTE_MS):
        raise ValueError("Q10 episode canonical 15m grid dışında.")
    front = row["frontRun"]
    if front["frontRunEvaluationStartMs"] != episode:
        raise ValueError("Q10 FRONT_RUN evaluation start episodeTime olmalıdır.")
    expected_end = episode + REVERSAL_5M_RESEARCH_WINDOW_MINUTES * MINUTE_MS
    if front.get("frontRunEvaluationEndMs") != expected_end:
        raise ValueError("Q10 FRONT_RUN evaluation end frozen 240m window ile uyuşmuyor.")
    first = front["firstEligible5mCloseBoundaryMs"]
    expected_first = episode + FIVE_MINUTES_MS
    if first != expected_first:
        raise ValueError("Q10 FRONT_RUN first eligible 5m close boundary bozuk.")
    if front.get("scanWindowMinutes") != REVERSAL_5M_RESEARCH_WINDOW_MINUTES:
        raise ValueError("Q10 FRONT_RUN scanWindowMinutes bozuk.")
    expected_grid = front.get("expected5mCloseBoundariesMs")
    evaluated_grid = front.get("evaluated5mCloseBoundariesMs")
    if not isinstance(expected_grid, list) or not isinstance(evaluated_grid, list):
        raise TypeError("Q10 FRONT_RUN scan grid list olmalıdır.")
    if any(
        isinstance(value, bool) or not isinstance(value, int)
        or value < expected_first or value > expected_end
        or (value - episode) % FIVE_MINUTES_MS
        for value in expected_grid
    ) or expected_grid != sorted(set(expected_grid)):
        raise ValueError("Q10 FRONT_RUN expected 5m scan grid bozuk.")
    if evaluated_grid != expected_grid[:len(evaluated_grid)]:
        raise ValueError("Q10 FRONT_RUN evaluated grid expected grid prefix'i olmalıdır.")
    resolved_through = front.get("frontRunResolvedThroughMs")
    expected_resolved = evaluated_grid[-1] if evaluated_grid else episode
    if resolved_through != expected_resolved:
        raise ValueError("Q10 FRONT_RUN resolved-through boundary bozuk.")
    if front.get("status") == NOT_TRIGGERED:
        if front.get("quality") != COMPLETE or front.get("unresolvedAtMs") is not None:
            raise ValueError("Q10 FRONT_RUN NOT_TRIGGERED full applicable scan gerektirir.")
        if evaluated_grid != expected_grid:
            raise ValueError("Q10 FRONT_RUN NOT_TRIGGERED scan grid incomplete.")
    if front.get("status") == TRIGGERED:
        if not evaluated_grid or front.get("firstObservedAtMs") != evaluated_grid[-1]:
            raise ValueError("Q10 FRONT_RUN trigger first causal observed prefix sonunda olmalıdır.")
    if front.get("unresolvedAtMs") is not None and front.get("status") == NOT_TRIGGERED:
        raise ValueError("Q10 FRONT_RUN unresolved prefix negative olamaz.")
    for field in ("expansion", "deceleration", "frontRun", "fastGiveback"):
        payload = row[field]
        if payload.get("status") not in {TRIGGERED, NOT_TRIGGERED, NOT_EVALUABLE}:
            raise ValueError(f"Q10 {field} status bozuk.")
        source_time = payload.get("firstObservedAtMs")
        if source_time is not None and int(source_time) < episode and field in {"frontRun", "fastGiveback"}:
            raise ValueError("Q10 trigger episode öncesinde olamaz.")
    for entry_field, trigger_field in (("frontRunEntry", "frontRun"), ("fastGivebackEntry", "fastGiveback")):
        entry = row.get(entry_field)
        trigger = row.get(trigger_field)
        if entry is not None:
            if trigger.get("status") != TRIGGERED:
                raise ValueError(f"Q10 {entry_field} triggered source gerektirir.")
            if (
                int(entry["entryTimeMs"]) != int(trigger["firstObservedAtMs"])
                or str(entry["entrySourceObservationId"]) != str(trigger["sourceObservationId"])
                or not math.isclose(float(entry["entryPrice"]), float(trigger["entryPrice"]), rel_tol=0.0, abs_tol=1e-12)
            ):
                raise ValueError(f"Q10 {entry_field} source-derived entry attributes mismatch.")
            expected_entry_id = q10_entry_id(
                row["q10EpisodeId"], entry["entryFamily"],
                entry["entrySourceObservationId"], entry["entryTimeMs"],
            )
            if entry["q10EntryId"] != expected_entry_id:
                raise ValueError(f"Q10 {entry_field} stable identity mismatch.")

    chosen = row["chosenEntry"]
    if chosen.get("status") not in {RESOLVED, UNRESOLVED, NO_ENTRY}:
        raise ValueError("Q10 chosenEntry status bozuk.")
    if chosen.get("status") == RESOLVED:
        source_id = chosen.get("entrySourceObservationId")
        if not isinstance(source_id, str) or not source_id:
            raise ValueError("Q10 resolved entry source identity gerektirir.")
        expected = q10_entry_id(row["q10EpisodeId"], chosen["entryFamily"], source_id, chosen["entryTimeMs"])
        if chosen["q10EntryId"] != expected:
            raise ValueError("Q10 stable entry identity mismatch.")
        if chosen["entryTimeMs"] != chosen["decisionTimeMs"] or chosen["featureCutoffTimeMs"] != chosen["decisionTimeMs"]:
            raise ValueError("Q10 research entry chronology bozuk.")
    if row["entry5mBar"] is not None:
        bar = row["entry5mBar"]
        if bar["closeBoundaryMs"] != chosen.get("entryTimeMs"):
            raise ValueError("Q10 entry5m boundary chosen entry ile uyuşmuyor.")
    forbidden = _forbidden_paths({key: value for key, value in row.items() if key not in {"deferredProvenance"}})
    if forbidden:
        raise ValueError(f"Q10 causal X future/outcome field içeriyor: {forbidden}")

    geometry = row.get("entry5mGeometry")
    if geometry is not None:
        if not isinstance(geometry, Mapping) or set(geometry) != _Q10_ENTRY_5M_GEOMETRY_FIELDS:
            raise ValueError("Q10 entry5m geometry contract bozuk.")
        range_abs = _finite(geometry["rangeAbs"], "entry5mGeometry.rangeAbs")
        if range_abs < 0.0:
            raise ValueError("Q10 entry5mGeometry.rangeAbs negatif olamaz.")

    market_context = row.get("marketContext")
    expected_context_quality = UNAVAILABLE if market_context is None else market_context.get("marketContextQuality")
    if expected_context_quality not in {COMPLETE, PARTIAL, UNAVAILABLE}:
        raise ValueError("Q10 market-context quality contract bozuk.")
    quality_by_family = row.get("qualityByFamily")
    if not isinstance(quality_by_family, Mapping) or quality_by_family.get("marketContext") != expected_context_quality:
        raise ValueError("Q10 market-context family quality source quality ile uyuşmuyor.")
    if not isinstance(row["qualityReasons"], list) or len(row["qualityReasons"]) != len(set(row["qualityReasons"])):
        raise ValueError("Q10 qualityReasons unique list olmalıdır.")
    expected_context_reason = f"MARKET_CONTEXT_{expected_context_quality}"
    if market_context is not None and expected_context_quality != COMPLETE and expected_context_reason not in row["qualityReasons"]:
        raise ValueError("Q10 market-context non-complete reason eksik.")
    if expected_context_quality == COMPLETE and expected_context_reason in row["qualityReasons"]:
        raise ValueError("Q10 complete market-context non-complete reason taşıyamaz.")
    for context_name, time_key in (
        ("oiContext", "oiObservedAtMs"), ("marketPhaseContext", "marketPhaseSourceAnalysisTimeMs"),
        ("marketContext", "marketContextSourceAnalysisTimeMs"),
    ):
        context = row.get(context_name)
        if context is not None and context.get(time_key) is not None and chosen.get("featureCutoffTimeMs") is not None:
            if int(context[time_key]) > int(chosen["featureCutoffTimeMs"]):
                raise ValueError(f"Q10 {context_name} future source.")
    if not isinstance(row["qualityReasons"], list) or not isinstance(row["missingFeatures"], list):
        raise TypeError("Q10 quality reasons/missing features list olmalıdır.")
    json.dumps(dict(row), ensure_ascii=False, sort_keys=True, allow_nan=False)


class Q10CausalStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path, key_field="q10EpisodeId", validator=validate_q10_causal_row)


def _entries_from_causal(rows: Sequence[Mapping]) -> list[dict]:
    entries: dict[str, dict] = {}
    for row in rows:
        for field in ("frontRunEntry", "fastGivebackEntry"):
            entry = row.get(field)
            if entry is None:
                continue
            entry_id = str(entry["q10EntryId"])
            payload = {**copy.deepcopy(entry), "q10EpisodeId": row["q10EpisodeId"],
                       "datasetId": row["datasetId"], "lifecycleId": row["lifecycleId"], "symbol": row["symbol"]}
            previous = entries.get(entry_id)
            if previous is not None and _canonical(previous) != _canonical(payload):
                raise Q10ReversalNativeIntegrityError("Q10 entry identity conflict.")
            entries[entry_id] = payload
    return [entries[key] for key in sorted(entries)]


def _required_front_run_keys(causal_rows: Sequence[Mapping]) -> set[tuple[str, int]]:
    """Exact causal FRONT_RUN scan boundaries represented by the frozen replay.

    Universal5m is authoritative for these boundaries, including explicit
    scheduled gaps.  Adding them to the required union documents A3 without
    permitting a fallback refetch of a Universal-covered missing bar.
    """
    keys: set[tuple[str, int]] = set()
    for row in causal_rows:
        symbol = str(row["symbol"])
        front = row["frontRun"]
        for boundary in front.get("expected5mCloseBoundariesMs") or []:
            keys.add((symbol, int(boundary)))
    return keys


def _required_outcome_keys(entries: Sequence[Mapping]) -> set[tuple[str, int]]:
    keys: set[tuple[str, int]] = set()
    for entry in entries:
        time_ms = int(entry["entryTimeMs"])
        symbol = str(entry["symbol"])
        for boundary in range(time_ms + FIVE_MINUTES_MS, time_ms + 120 * MINUTE_MS + 1, FIVE_MINUTES_MS):
            keys.add((symbol, boundary))
    return keys


def _build_outcomes(*, causal_rows: Sequence[Mapping], source_pool: Mapping[tuple[str, int], Mapping], source_hashes: Mapping[str, str], as_of_time_ms: int) -> list[dict]:
    output = []
    for entry in _entries_from_causal(causal_rows):
        entry_time = int(entry["entryTimeMs"])
        symbol = str(entry["symbol"])
        raw = [
            source_pool[(symbol, boundary)]
            for boundary in range(entry_time + FIVE_MINUTES_MS, entry_time + 120 * MINUTE_MS + 1, FIVE_MINUTES_MS)
            if (symbol, boundary) in source_pool
        ]
        outcome = build_short_outcome_5m(
            entry_time_ms=entry_time, entry_price=float(entry["entryPrice"]),
            raw_candles=raw, as_of_time_ms=as_of_time_ms,
        )
        row = {
            "schemaVersion": Q10_OUTCOME_SCHEMA_VERSION,
            "engineVersion": Q10_OUTCOME_ENGINE_VERSION,
            "labelDefinitionVersion": Q10_OUTCOME_LABEL_DEFINITION_VERSION,
            "q10OutcomeRecordId": q10_outcome_record_id(entry["q10EntryId"]),
            "q10EntryId": entry["q10EntryId"], "q10EpisodeId": entry["q10EpisodeId"],
            "datasetId": entry["datasetId"], "lifecycleId": entry["lifecycleId"], "symbol": symbol,
            "entryFamily": entry["entryFamily"], "entryTimeMs": entry_time,
            "entryPrice": float(entry["entryPrice"]),
            "entrySourceObservationId": entry["entrySourceObservationId"],
            "entrySourceResolution": entry["entrySourceResolution"],
            "outcome": outcome,
            "sourceQ10CausalArtifactSha256": source_hashes["causal"],
            "sourceUniversal5mArtifactSha256": source_hashes["universal"],
            "sourceQ10Tail5mArtifactSha256": source_hashes["tail"],
            "apiRequestCount": 0,
        }
        validate_q10_outcome_row(row)
        output.append(row)
    return sorted(output, key=lambda row: str(row["q10EntryId"]))


def validate_q10_outcome_row(row: Mapping) -> None:
    required = {
        "schemaVersion", "engineVersion", "labelDefinitionVersion", "q10OutcomeRecordId",
        "q10EntryId", "q10EpisodeId", "datasetId", "lifecycleId", "symbol", "entryFamily",
        "entryTimeMs", "entryPrice", "entrySourceObservationId", "entrySourceResolution",
        "outcome", "sourceQ10CausalArtifactSha256", "sourceUniversal5mArtifactSha256",
        "sourceQ10Tail5mArtifactSha256", "apiRequestCount",
    }
    if not isinstance(row, Mapping) or set(row) != required:
        raise ValueError("Q10 outcome row contract bozuk.")
    if row["schemaVersion"] != Q10_OUTCOME_SCHEMA_VERSION or row["engineVersion"] != Q10_OUTCOME_ENGINE_VERSION or row["labelDefinitionVersion"] != Q10_OUTCOME_LABEL_DEFINITION_VERSION:
        raise ValueError("Q10 outcome version contract bozuk.")
    if row["entryFamily"] not in {FRONT_RUN, FAST_GIVEBACK}:
        raise ValueError("Q10 outcome entry family bozuk.")
    if row["q10OutcomeRecordId"] != q10_outcome_record_id(row["q10EntryId"]):
        raise ValueError("Q10 outcome identity mismatch.")
    validate_short_outcome(row["outcome"])
    if row["outcome"]["entryTimeMs"] != row["entryTimeMs"] or not math.isclose(float(row["outcome"]["entryPrice"]), float(row["entryPrice"]), rel_tol=0.0, abs_tol=1e-12):
        raise ValueError("Q10 outcome entry authority mismatch.")
    if row["apiRequestCount"] != 0:
        raise ValueError("Q10 outcome Y network request yapamaz.")


class Q10OutcomeStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path, key_field="q10OutcomeRecordId", validator=validate_q10_outcome_row)


def _authoritative_inputs(root: Path):
    dataset_id = _run_dataset_id(root)
    stage4_rows, _raw = load_and_validate_stage4_inputs(root / FEATURE_PATH_FILENAME, root / MARKET_STRUCTURE_RAW_FILENAME)
    v02_rows = _load_v02_authority(root, stage4_rows)
    universal_rows, universal_summary = load_and_validate_universal_5m_outputs(root)
    stage5_rows, _stage5_summary = load_and_validate_stage5_outputs(run_dir=root)
    market_context_rows, _manifest = _load_market_context_dependency(root, dataset_id)
    return dataset_id, stage4_rows, v02_rows, universal_rows, universal_summary, stage5_rows, market_context_rows


def _run_as_of_ms(root: Path) -> int:
    try:
        payload = json.loads((root / "run_metadata.json").read_text(encoding="utf-8"))
        text = payload.get("serverTimeAtRunUtc") if isinstance(payload, Mapping) else None
        if not isinstance(text, str) or not text:
            raise ValueError("serverTimeAtRunUtc missing")
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as error:
        raise Q10ReversalNativeIntegrityError(f"Q10 run as-of authority okunamadı: {error}") from error


def _source_hashes(root: Path) -> dict[str, str]:
    return {
        "stage4": logical_artifact_sha256(root / FEATURE_PATH_FILENAME),
        "v02": logical_artifact_sha256(root / V02_PATH_FILENAME),
        "universal": logical_artifact_sha256(root / UNIVERSAL_5M_PATH_RELATIVE),
        "tail": logical_artifact_sha256(root / Q10_TAIL_PATH_RELATIVE),
        "stage5": logical_artifact_sha256(root / DERIVED_PATH_FILENAME),
        "marketContext": logical_artifact_sha256(root / "research_market_context" / "market_context_summary.jsonl"),
    }


def _write_store_rebuild(store_cls, path: Path, rows: Sequence[Mapping]) -> None:
    if path.exists():
        path.unlink()
    sealed = path.with_name(path.name + ".zst")
    if sealed.exists():
        raise Q10ReversalNativeIntegrityError(f"Sealed destination exists during rebuild: {sealed}")
    store = store_cls(path)
    store.append_many(rows)
    store.ensure_exists()


def run_q10_reversal_native_artifacts(
    run_dir: str | Path, *, source: Q10FiveMinuteSource, as_of_time_ms: int,
) -> dict[str, object]:
    root = Path(run_dir)
    dataset_id, stage4_rows, v02_rows, universal_rows, universal_summary, stage5_rows, market_context_rows = _authoritative_inputs(root)
    authoritative_as_of_ms = _run_as_of_ms(root)
    tail_path = root / Q10_TAIL_PATH_RELATIVE
    if tail_path.exists():
        tail_path.unlink()
    Q10TailStore(tail_path).ensure_exists()
    requests_before = source.tail_request_count

    # A3: deterministic fixed-point source planning.  FRONT_RUN scan keys are
    # source-derived before the bars exist; newly resolved FRONT_RUN entries can
    # then extend the union by their full frozen 120m outcome horizon.
    required_keys: set[tuple[str, int]] = set()
    causal_rows: list[dict] = []
    for _iteration in range(4):
        tail_rows = source.fetched_rows(dataset_id=dataset_id, required_keys=required_keys)
        _write_store_rebuild(Q10TailStore, tail_path, tail_rows)
        hashes = _source_hashes(root)
        causal_rows = _build_causal_rows(
            dataset_id=dataset_id, stage4_rows=stage4_rows, v02_rows=v02_rows,
            universal_rows=universal_rows, stage5_rows=stage5_rows,
            market_context_rows=market_context_rows, tail_rows=tail_rows, source_hashes=hashes,
        )
        desired = _required_front_run_keys(causal_rows) | _required_outcome_keys(_entries_from_causal(causal_rows))
        new_required = desired - required_keys
        required_keys |= desired
        if not new_required:
            break
        source.ensure_required_keys(required_keys, as_of_time_ms=authoritative_as_of_ms)
    else:
        raise Q10ReversalNativeIntegrityError("Q10 required 5m source union fixed-point converge etmedi.")

    # Final tail/hash and causal projection after the complete required union.
    tail_rows = source.fetched_rows(dataset_id=dataset_id, required_keys=required_keys)
    _write_store_rebuild(Q10TailStore, tail_path, tail_rows)
    hashes = _source_hashes(root)
    causal_rows = _build_causal_rows(
        dataset_id=dataset_id, stage4_rows=stage4_rows, v02_rows=v02_rows,
        universal_rows=universal_rows, stage5_rows=stage5_rows,
        market_context_rows=market_context_rows, tail_rows=tail_rows, source_hashes=hashes,
    )
    final_required = _required_front_run_keys(causal_rows) | _required_outcome_keys(_entries_from_causal(causal_rows))
    if not final_required.issubset(required_keys):
        raise Q10ReversalNativeIntegrityError("Q10 final source requirement fixed-point sonrasında genişledi.")
    required_keys |= final_required

    causal_path = root / Q10_CAUSAL_PATH_RELATIVE
    _write_store_rebuild(Q10CausalStore, causal_path, causal_rows)
    hashes["causal"] = logical_artifact_sha256(causal_path)
    pool, _ = _source_pool(universal_rows, tail_rows)
    outcome_rows = _build_outcomes(
        causal_rows=causal_rows, source_pool=pool, source_hashes=hashes,
        as_of_time_ms=authoritative_as_of_ms,
    )
    outcome_path = root / Q10_OUTCOME_PATH_RELATIVE
    _write_store_rebuild(Q10OutcomeStore, outcome_path, outcome_rows)

    front_run_required_keys = _required_front_run_keys(causal_rows)
    outcome_required_keys = _required_outcome_keys(_entries_from_causal(causal_rows))
    front_status = defaultdict(int)
    fast_status = defaultdict(int)
    chosen_status = defaultdict(int)
    for row in causal_rows:
        front_status[row["frontRun"]["status"]] += 1
        fast_status[row["fastGiveback"]["status"]] += 1
        chosen_status[row["chosenEntry"]["status"]] += 1
    horizon_quality_counts: dict[str, dict[str, int]] = {}
    for minutes in SHORT_OUTCOME_HORIZONS_MINUTES:
        key = f"{minutes}m"
        counts: dict[str, int] = defaultdict(int)
        for row in outcome_rows:
            counts[str(row["outcome"]["horizons"][key]["quality"])] += 1
        horizon_quality_counts[key] = dict(sorted(counts.items()))
    stage4_lifecycles = {str(row["lifecycleId"]) for row in stage4_rows}
    expansion_lifecycles = {str(row["lifecycleId"]) for row in causal_rows if row["expansion"]["status"] == TRIGGERED}

    tail_summary = {
        "schemaVersion": Q10_TAIL_SCHEMA_VERSION, "engineVersion": Q10_TAIL_ENGINE_VERSION,
        "datasetId": dataset_id, "persistedScheduledBoundaryCount": len(tail_rows),
        "observedTailBarCount": sum(row["closed5mBar"] is not None for row in tail_rows),
        "missingTailBarCount": sum(row["closed5mBar"] is None for row in tail_rows),
        "tail5mRequestCount": source.tail_request_count,
        "nativeIncrementalTail5mRequestCount": source.tail_request_count - requests_before,
        "sourceAdapterTotalFallbackRequestCount": source.tail_request_count,
        "universal5mReusedBarCount": source.observed_universal_required_count(required_keys),
        "tail5mFetchedBarCount": sum(row["closed5mBar"] is not None for row in tail_rows),
        "frontRunRequired5mBoundaryCount": len(front_run_required_keys),
        "outcomeRequired5mBoundaryCount": len(outcome_required_keys),
        "required5mBoundaryUnionCount": len(required_keys),
        "requiredUncoveredAttemptedBoundaryCount": sum(
            1 for key in required_keys if key not in source._covered and key in source._attempted_uncovered
        ),
        "tailArtifactSha256": logical_artifact_sha256(tail_path),
        "canonicalBarIdentity": "datasetId+symbol+closeBoundaryMs",
    }
    causal_summary = {
        "schemaVersion": Q10_CAUSAL_SCHEMA_VERSION, "engineVersion": Q10_CAUSAL_ENGINE_VERSION,
        "datasetId": dataset_id,
        "totalCanonicalLifecycles": len(stage4_lifecycles),
        "v02EvaluableLifecycleCount": len({str(row["lifecycleId"]) for row in v02_rows if row["microReversalV02"].get("dataQuality") == COMPLETE}),
        "expansionLifecycleCount": len(expansion_lifecycles),
        "decelerationEpisodeCount": len(causal_rows),
        "episodeCount": len(causal_rows),
        "frontRunApplicableEpisodeCount": len(causal_rows),
        "frontRunTriggeredEpisodeCount": front_status[TRIGGERED],
        "frontRunNotTriggeredEpisodeCount": front_status[NOT_TRIGGERED],
        "frontRunNotEvaluableEpisodeCount": front_status[NOT_EVALUABLE],
        "fastGivebackApplicableEpisodeCount": len(causal_rows),
        "fastGivebackTriggeredEpisodeCount": fast_status[TRIGGERED],
        "fastGivebackNotTriggeredEpisodeCount": fast_status[NOT_TRIGGERED],
        "fastGivebackNotEvaluableEpisodeCount": fast_status[NOT_EVALUABLE],
        "chosenEntryResolvedEpisodeCount": chosen_status[RESOLVED],
        "chosenEntryUnresolvedEpisodeCount": chosen_status[UNRESOLVED],
        "noEntryEpisodeCount": chosen_status[NO_ENTRY],
        "frontRunStatusCounts": dict(sorted(front_status.items())),
        "fastGivebackStatusCounts": dict(sorted(fast_status.items())),
        "chosenEntryStatusCounts": dict(sorted(chosen_status.items())),
        "causalArtifactSha256": logical_artifact_sha256(causal_path),
        "sourceStage4ArtifactSha256": hashes["stage4"], "sourceV02ArtifactSha256": hashes["v02"],
        "sourceUniversal5mArtifactSha256": hashes["universal"], "sourceQ10Tail5mArtifactSha256": hashes["tail"],
        "sourceStage5ArtifactSha256": hashes["stage5"], "sourceMarketContextArtifactSha256": hashes["marketContext"],
        "genesisSrProvenance": "DEFER_TO_PHASE_8",
    }
    outcome_summary = {
        "schemaVersion": Q10_OUTCOME_SCHEMA_VERSION, "engineVersion": Q10_OUTCOME_ENGINE_VERSION,
        "labelDefinitionVersion": Q10_OUTCOME_LABEL_DEFINITION_VERSION,
        "datasetId": dataset_id, "outcomeEntryCount": len(outcome_rows),
        "outcomeEvaluableEntryCount": sum(
            any(row["outcome"]["horizons"][f"{minutes}m"]["quality"] == OUTCOME_COMPLETE
                for minutes in SHORT_OUTCOME_HORIZONS_MINUTES)
            for row in outcome_rows
        ),
        "outcomePartialEntryCount": sum(row["outcome"]["status"] != OUTCOME_COMPLETE for row in outcome_rows),
        "completeOutcomeCount": sum(row["outcome"]["status"] == OUTCOME_COMPLETE for row in outcome_rows),
        "partialOutcomeCount": sum(row["outcome"]["status"] != OUTCOME_COMPLETE for row in outcome_rows),
        "horizonQualityCounts": horizon_quality_counts,
        "outcomeArtifactSha256": logical_artifact_sha256(outcome_path), "apiRequestCount": 0,
        "sourceQ10CausalArtifactSha256": hashes["causal"],
        "sourceUniversal5mArtifactSha256": hashes["universal"], "sourceQ10Tail5mArtifactSha256": hashes["tail"],
    }
    write_json_atomic(root / Q10_TAIL_SUMMARY_RELATIVE, tail_summary)
    write_json_atomic(root / Q10_CAUSAL_SUMMARY_RELATIVE, causal_summary)
    write_json_atomic(root / Q10_OUTCOME_SUMMARY_RELATIVE, outcome_summary)
    return {"tailSummary": tail_summary, "causalSummary": causal_summary, "outcomeSummary": outcome_summary}


def load_and_validate_q10_reversal_outputs(run_dir: str | Path) -> tuple[list[dict], list[dict], list[dict]]:
    root = Path(run_dir)
    dataset_id, stage4_rows, v02_rows, universal_rows, _universal_summary, stage5_rows, market_context_rows = _authoritative_inputs(root)
    tail_store = Q10TailStore(root / Q10_TAIL_PATH_RELATIVE)
    tail_rows = tail_store.payloads_in_file_order()
    hashes = _source_hashes(root)
    expected_causal = _build_causal_rows(
        dataset_id=dataset_id, stage4_rows=stage4_rows, v02_rows=v02_rows,
        universal_rows=universal_rows, stage5_rows=stage5_rows, market_context_rows=market_context_rows,
        tail_rows=tail_rows, source_hashes=hashes,
    )
    expected_required_keys = (
        _required_front_run_keys(expected_causal)
        | _required_outcome_keys(_entries_from_causal(expected_causal))
    )
    universal_covered_keys = {
        (str(row["symbol"]), int(row["analysisTimeMs"])) for row in universal_rows
    }
    expected_tail_keys = expected_required_keys - universal_covered_keys
    actual_tail_keys = {
        (str(row["symbol"]), int(row["closeBoundaryMs"])) for row in tail_rows
    }
    if actual_tail_keys != expected_tail_keys:
        missing = sorted(expected_tail_keys - actual_tail_keys)
        extra = sorted(actual_tail_keys - expected_tail_keys)
        raise Q10ReversalNativeIntegrityError(
            f"Q10 tail required-union schedule mismatch: missing={missing[:5]} extra={extra[:5]}"
        )
    causal_store = Q10CausalStore(root / Q10_CAUSAL_PATH_RELATIVE)
    causal_rows = causal_store.payloads_in_file_order()
    if [_canonical(row) for row in causal_rows] != [_canonical(row) for row in expected_causal]:
        raise Q10ReversalNativeIntegrityError("Q10 causal durable semantic reprojection mismatch.")
    hashes["causal"] = logical_artifact_sha256(root / Q10_CAUSAL_PATH_RELATIVE)
    pool, _ = _source_pool(universal_rows, tail_rows)
    as_of = _run_as_of_ms(root)
    expected_outcomes = _build_outcomes(causal_rows=causal_rows, source_pool=pool, source_hashes=hashes, as_of_time_ms=as_of)
    outcome_store = Q10OutcomeStore(root / Q10_OUTCOME_PATH_RELATIVE)
    outcome_rows = outcome_store.payloads_in_file_order()
    if [_canonical(row) for row in outcome_rows] != [_canonical(row) for row in expected_outcomes]:
        raise Q10ReversalNativeIntegrityError("Q10 outcome durable semantic reprojection mismatch.")
    # Summaries are attestations only: verify hashes/counts after source-derived replay.
    for relative, expected_sha in (
        (Q10_TAIL_SUMMARY_RELATIVE, logical_artifact_sha256(root / Q10_TAIL_PATH_RELATIVE)),
        (Q10_CAUSAL_SUMMARY_RELATIVE, logical_artifact_sha256(root / Q10_CAUSAL_PATH_RELATIVE)),
        (Q10_OUTCOME_SUMMARY_RELATIVE, logical_artifact_sha256(root / Q10_OUTCOME_PATH_RELATIVE)),
    ):
        try:
            summary = json.loads((root / relative).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise Q10ReversalNativeIntegrityError(f"Q10 summary okunamadı: {relative}: {error}") from error
        sha_fields = [key for key in summary if key.endswith("ArtifactSha256")]
        own = [key for key in sha_fields if key in {"tailArtifactSha256", "causalArtifactSha256", "outcomeArtifactSha256"}]
        if own and summary[own[0]] != expected_sha:
            raise Q10ReversalNativeIntegrityError(f"Q10 summary own SHA mismatch: {relative}")
    return tail_rows, causal_rows, outcome_rows
