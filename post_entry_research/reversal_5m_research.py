"""Raw closed-5m research path for frozen V0.2 DECELERATION episodes.

The recorder is independent from the micro signal lifecycle and deliberately
continues after MICRO_FAST_GIVEBACK.  It stores a fixed 240-minute OHLC window
so arbitrary close-price entries through +120m retain a full +120m outcome
path for offline analysis.
"""
from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path

from artifact_catalog import artifact_exists, open_artifact_text, resolve_artifact_path, ArtifactCatalogError
from typing import Callable, Mapping, Sequence

from .micro_fast_giveback import build_short_outcome_5m
from .micro_reversal import (
    FIVE_MINUTES_MS,
    MINUTE_MS,
    Micro5mDataUnavailableError,
    Micro5mProvider,
    MicroReversalWatchRepository,
    build_watch_id,
)


REVERSAL_5M_RESEARCH_PATH_FILENAME = "reversal_5m_research_path.jsonl"
REVERSAL_5M_RESEARCH_SUMMARY_FILENAME = "reversal_5m_research_summary.json"
REVERSAL_5M_RESEARCH_SCHEMA_VERSION = "1.0"
REVERSAL_5M_RESEARCH_ENGINE_VERSION = "1.0-raw-ohlc-240m"
REVERSAL_5M_RESEARCH_WINDOW_MINUTES = 240

_FIELDS = {
    "schemaVersion", "engineVersion", "watchId", "lifecycleId", "symbol",
    "episodeTimeMs", "analysisTimeMs", "minutesSinceDeceleration",
    "v02StateAt5mTime", "open", "high", "low", "close",
    "runningPeakPrice", "runningPeakReturnPct", "currentReturnPct",
    "givebackPctPoints", "givebackFraction", "dataQuality",
}


class Reversal5mResearchError(RuntimeError):
    pass


class Reversal5mResearchCorruptionError(Reversal5mResearchError):
    pass


class Reversal5mResearchIdentityConflict(Reversal5mResearchError):
    pass


def _finite_positive(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise TypeError(f"{name} numeric olmalıdır.")
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"{name} finite ve >0 olmalıdır.")
    return number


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


def _canonical(row: Mapping) -> str:
    return json.dumps(
        dict(row), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def _market_candle_key(row: Mapping) -> tuple[str, int]:
    return str(row["symbol"]), int(row["analysisTimeMs"])


def _ohlc(row: Mapping) -> tuple[float, float, float, float]:
    return tuple(float(row[name]) for name in ("open", "high", "low", "close"))


def _watch_metadata(row: Mapping) -> tuple[str, str, int]:
    return (
        str(row["lifecycleId"]), str(row["symbol"]), int(row["episodeTimeMs"]),
    )


def _raw_ohlc(raw: Mapping | Sequence) -> tuple[int, int, float, float, float, float]:
    if isinstance(raw, Mapping):
        open_time = raw.get("openTimeMs")
        close_time = raw.get("closeTimeMs")
        open_price = raw.get("open")
        high = raw.get("high")
        low = raw.get("low")
        close = raw.get("close")
    elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)):
        if len(raw) < 7:
            raise ValueError("Research 5m Binance candle en az 7 alan içermelidir.")
        open_time, open_price, high, low, close, close_time = (
            raw[0], raw[1], raw[2], raw[3], raw[4], raw[6]
        )
    else:
        raise TypeError("Research 5m candle mapping veya sequence olmalıdır.")
    if isinstance(open_time, bool) or not isinstance(int(open_time), int):
        raise TypeError("Research 5m openTimeMs int olmalıdır.")
    open_ms = int(open_time)
    close_ms = int(close_time)
    if open_ms < 0 or close_ms not in {
        open_ms + FIVE_MINUTES_MS - 1, open_ms + FIVE_MINUTES_MS,
    }:
        raise ValueError("Research candle tam kapalı 5m genişliğinde olmalıdır.")
    prices = tuple(_finite_positive(value, name) for value, name in (
        (open_price, "open"), (high, "high"), (low, "low"), (close, "close"),
    ))
    open_value, high_value, low_value, close_value = prices
    if high_value < max(open_value, low_value, close_value):
        raise ValueError("Research high OHLC maksimumunun altında olamaz.")
    if low_value > min(open_value, high_value, close_value):
        raise ValueError("Research low OHLC minimumunun üstünde olamaz.")
    return open_ms, close_ms, open_value, high_value, low_value, close_value


def validate_reversal_5m_research_row(row: Mapping) -> None:
    if set(row) != _FIELDS:
        raise ValueError(f"Research 5m alanları bozuk: {sorted(set(row) ^ _FIELDS)}")
    if row["schemaVersion"] != REVERSAL_5M_RESEARCH_SCHEMA_VERSION:
        raise ValueError("Research 5m schemaVersion desteklenmiyor.")
    if row["engineVersion"] != REVERSAL_5M_RESEARCH_ENGINE_VERSION:
        raise ValueError("Research 5m engineVersion desteklenmiyor.")
    if not isinstance(row["watchId"], str) or not row["watchId"]:
        raise ValueError("Research watchId bozuk.")
    for name in ("lifecycleId", "symbol", "v02StateAt5mTime"):
        if not isinstance(row[name], str) or not row[name]:
            raise ValueError(f"Research {name} bozuk.")
    episode = row["episodeTimeMs"]
    analysis = row["analysisTimeMs"]
    if any(isinstance(value, bool) or not isinstance(value, int) for value in (episode, analysis)):
        raise TypeError("Research episode/analysis zamanı int olmalıdır.")
    if not episode < analysis <= episode + REVERSAL_5M_RESEARCH_WINDOW_MINUTES * MINUTE_MS:
        raise ValueError("Research analysis zamanı 240m episode penceresi dışında.")
    if episode % FIVE_MINUTES_MS:
        raise ValueError("Research episode zamanı 5m sınırına hizalı değil.")
    if row["watchId"] != build_watch_id(str(row["lifecycleId"]), episode):
        raise ValueError("Research watchId lifecycle/episode identity ile uyuşmuyor.")
    if (analysis - episode) % FIVE_MINUTES_MS:
        raise ValueError("Research analysis zamanı 5m hizalı değil.")
    if row["minutesSinceDeceleration"] != (analysis - episode) // MINUTE_MS:
        raise ValueError("Research minutesSinceDeceleration uyuşmuyor.")
    open_value, high, low, close = (
        _finite_positive(row[name], name) for name in ("open", "high", "low", "close")
    )
    if high < max(open_value, low, close) or low > min(open_value, high, close):
        raise ValueError("Research OHLC sırası bozuk.")
    running_peak_price = _finite_positive(row["runningPeakPrice"], "runningPeakPrice")
    if running_peak_price < high:
        raise ValueError("Research runningPeakPrice candle high altında olamaz.")
    for name in (
        "runningPeakReturnPct", "currentReturnPct",
        "givebackPctPoints", "givebackFraction",
    ):
        value = row[name]
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
        ):
            raise ValueError(f"Research {name} finite numeric/null olmalıdır.")
    if row["givebackPctPoints"] is None or float(row["givebackPctPoints"]) < -1e-12:
        raise ValueError("Research givebackPctPoints non-negative numeric olmalıdır.")
    if row["givebackFraction"] is not None and float(row["givebackFraction"]) < -1e-12:
        raise ValueError("Research givebackFraction non-negative/null olmalıdır.")
    if row["dataQuality"] != "COMPLETE":
        raise ValueError("Persisted research row yalnız COMPLETE olabilir.")


class Reversal5mResearchPathStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._rows: dict[tuple[str, int], dict] = {}
        self._market_ohlc: dict[tuple[str, int], tuple[float, float, float, float]] = {}
        self._watch_metadata: dict[str, tuple[str, str, int]] = {}
        self._watch_times: dict[str, set[int]] = {}
        self._read_only_sealed = False
        self._load()

    @staticmethod
    def _validate_contiguous_times(
        watch_id: str, episode_time_ms: int, times: set[int],
    ) -> None:
        if not times:
            return
        first = min(times)
        last = max(times)
        expected_count = (last - episode_time_ms) // FIVE_MINUTES_MS
        if (
            first != episode_time_ms + FIVE_MINUTES_MS
            or len(times) != expected_count
        ):
            raise ValueError(f"Research watch 5m path contiguous değil: {watch_id}")

    def _load(self) -> None:
        if not artifact_exists(self.path):
            return
        try:
            physical = resolve_artifact_path(self.path, require_exists=True)
            self._read_only_sealed = physical.name.endswith(".jsonl.zst")
            with open_artifact_text(self.path) as handle:
                lines = handle.read().splitlines()
            for number, raw in enumerate(lines, 1):
                if not raw.strip():
                    raise ValueError(f"{number}: boş research JSONL satırı")
                row = json.loads(raw)
                validate_reversal_5m_research_row(row)
                key = (str(row["watchId"]), int(row["analysisTimeMs"]))
                if key in self._rows:
                    raise ValueError(f"{number}: duplicate research identity {key}")
                market_key = _market_candle_key(row)
                market_value = _ohlc(row)
                previous_market_value = self._market_ohlc.get(market_key)
                if (
                    previous_market_value is not None
                    and previous_market_value != market_value
                ):
                    raise ValueError(
                        f"{number}: aynı market candle farklı OHLC içeriyor {market_key}"
                    )
                watch_id = str(row["watchId"])
                watch_metadata = _watch_metadata(row)
                previous_watch_metadata = self._watch_metadata.get(watch_id)
                if (
                    previous_watch_metadata is not None
                    and previous_watch_metadata != watch_metadata
                ):
                    raise ValueError(
                        f"{number}: aynı watch farklı metadata içeriyor {watch_id}"
                    )
                self._rows[key] = copy.deepcopy(row)
                self._market_ohlc[market_key] = market_value
                self._watch_metadata[watch_id] = watch_metadata
                self._watch_times.setdefault(watch_id, set()).add(key[1])
            for watch_id, times in self._watch_times.items():
                self._validate_contiguous_times(
                    watch_id, self._watch_metadata[watch_id][2], times,
                )
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as error:
            raise Reversal5mResearchCorruptionError(
                f"Research 5m path okunamadı: {error}"
            ) from error

    def _assert_writable(self) -> None:
        if self._read_only_sealed:
            raise ArtifactCatalogError(
                f"Sealed artifact read-only; write reddedildi: {self.path.name}"
            )

    def _flush(self) -> None:
        self._assert_writable()
        payload = "".join(
            json.dumps(self._rows[key], ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"
            for key in sorted(self._rows)
        ).encode("utf-8")
        _atomic_write(self.path, payload)

    def rows(self) -> tuple[dict, ...]:
        return tuple(copy.deepcopy(self._rows[key]) for key in sorted(self._rows))

    def rows_for_watch(self, watch_id: str) -> tuple[dict, ...]:
        return tuple(
            copy.deepcopy(self._rows[key]) for key in sorted(self._rows)
            if key[0] == watch_id
        )

    def counts_by_watch(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for watch_id, _analysis_time_ms in self._rows:
            counts[watch_id] = counts.get(watch_id, 0) + 1
        return counts

    def upsert_many(self, rows: Sequence[Mapping]) -> tuple[int, int]:
        """Validate the complete batch before mutating or flushing the store."""
        self._assert_writable()
        staged: dict[tuple[str, int], dict] = {}
        staged_market: dict[
            tuple[str, int], tuple[float, float, float, float]
        ] = {}
        staged_watch: dict[str, tuple[str, str, int]] = {}
        staged_times: dict[str, set[int]] = {}
        duplicates = 0
        for source in rows:
            row = copy.deepcopy(dict(source))
            validate_reversal_5m_research_row(row)
            key = (str(row["watchId"]), int(row["analysisTimeMs"]))
            watch_id = key[0]
            watch_metadata = _watch_metadata(row)
            previous_watch_metadata = staged_watch.get(
                watch_id, self._watch_metadata.get(watch_id)
            )
            if (
                previous_watch_metadata is not None
                and previous_watch_metadata != watch_metadata
            ):
                raise Reversal5mResearchIdentityConflict(
                    f"Aynı watch farklı metadata içeriyor: {watch_id}"
                )
            staged_watch[watch_id] = watch_metadata
            market_key = _market_candle_key(row)
            market_value = _ohlc(row)
            previous_market_value = staged_market.get(
                market_key, self._market_ohlc.get(market_key)
            )
            if (
                previous_market_value is not None
                and previous_market_value != market_value
            ):
                raise Reversal5mResearchIdentityConflict(
                    f"Aynı market candle farklı OHLC içeriyor: {market_key}"
                )
            staged_market[market_key] = market_value
            previous = staged.get(key)
            if previous is not None:
                if _canonical(previous) != _canonical(row):
                    raise Reversal5mResearchIdentityConflict(
                        f"Research batch aynı candle için farklı payload içeriyor: {key}"
                    )
                duplicates += 1
                continue
            previous = self._rows.get(key)
            if previous is not None:
                if _canonical(previous) != _canonical(row):
                    raise Reversal5mResearchIdentityConflict(
                        f"Research candle değişti: {key}"
                    )
                duplicates += 1
                continue
            staged[key] = row
            staged_times.setdefault(watch_id, set()).add(key[1])
        if staged:
            for watch_id, new_times in staged_times.items():
                combined_times = set(self._watch_times.get(watch_id, ()))
                combined_times.update(new_times)
                try:
                    self._validate_contiguous_times(
                        watch_id, staged_watch[watch_id][2], combined_times,
                    )
                except ValueError as error:
                    raise Reversal5mResearchIdentityConflict(str(error)) from error
            self._rows.update(staged)
            try:
                self._flush()
            except Exception:
                for key in staged:
                    self._rows.pop(key, None)
                raise
            self._market_ohlc.update(staged_market)
            self._watch_metadata.update(staged_watch)
            for watch_id, analysis_time in staged:
                self._watch_times.setdefault(watch_id, set()).add(analysis_time)
        return len(staged), duplicates


def _state_resolver(
    history: Mapping[str, Sequence[tuple[int, str]]], watch_id: str,
) -> Callable[[int], str]:
    ordered = sorted(history.get(watch_id, ()))
    if not ordered:
        raise ValueError(f"Research V0.2 state history eksik: {watch_id}")

    def resolve(analysis_time_ms: int) -> str:
        eligible = [state for effective, state in ordered if effective <= analysis_time_ms]
        return eligible[-1] if eligible else ordered[0][1]

    return resolve


def build_research_rows(
    *, state, raw_candles: Sequence[Mapping | Sequence],
    as_of_time_ms: int, state_at: Callable[[int], str],
) -> list[dict[str, object]]:
    end = min(
        state.episode_time_ms + REVERSAL_5M_RESEARCH_WINDOW_MINUTES * MINUTE_MS,
        as_of_time_ms - (as_of_time_ms % FIVE_MINUTES_MS),
    )
    by_analysis = {}
    for raw in raw_candles:
        open_ms, _close_ms, open_price, high, low, close = _raw_ohlc(raw)
        analysis = open_ms + FIVE_MINUTES_MS
        if not state.episode_time_ms < analysis <= end:
            continue
        value = (open_price, high, low, close)
        previous = by_analysis.get(analysis)
        if previous is not None and previous != value:
            raise ValueError("Research aynı 5m zamanda farklı OHLC içeriyor.")
        by_analysis[analysis] = value
    running_peak = float(state.running_peak_price_at_activation)
    entry = float(state.original_long_entry_price)
    rows = []
    # Derived peak/giveback values must never cross a missing candle. Persist
    # only the contiguous prefix; a later resume can safely recompute and fill
    # the remainder without conflicting with rows based on incomplete history.
    for analysis in range(
        state.episode_time_ms + FIVE_MINUTES_MS,
        end + 1,
        FIVE_MINUTES_MS,
    ):
        values = by_analysis.get(analysis)
        if values is None:
            break
        open_price, high, low, close = values
        running_peak = max(running_peak, high)
        peak_return = (running_peak / entry - 1.0) * 100.0
        current_return = (close / entry - 1.0) * 100.0
        giveback = peak_return - current_return
        fraction = None if peak_return <= 0.0 else giveback / peak_return
        row = {
            "schemaVersion": REVERSAL_5M_RESEARCH_SCHEMA_VERSION,
            "engineVersion": REVERSAL_5M_RESEARCH_ENGINE_VERSION,
            "watchId": state.watch_id, "lifecycleId": state.lifecycle_id,
            "symbol": state.symbol, "episodeTimeMs": state.episode_time_ms,
            "analysisTimeMs": analysis,
            "minutesSinceDeceleration": (analysis - state.episode_time_ms) // MINUTE_MS,
            "v02StateAt5mTime": state_at(analysis),
            "open": open_price, "high": high, "low": low, "close": close,
            "runningPeakPrice": running_peak,
            "runningPeakReturnPct": peak_return,
            "currentReturnPct": current_return,
            "givebackPctPoints": giveback,
            "givebackFraction": fraction,
            "dataQuality": "COMPLETE",
        }
        validate_reversal_5m_research_row(row)
        rows.append(row)
    return rows


def record_reversal_5m_research_path(
    *, repository: MicroReversalWatchRepository,
    state_history: Mapping[str, Sequence[tuple[int, str]]],
    store: Reversal5mResearchPathStore, provider: Micro5mProvider,
    as_of_time_ms: int,
) -> dict[str, int]:
    requests = unavailable = 0
    pending_rows: list[dict[str, object]] = []
    existing_counts = store.counts_by_watch()
    raw_window_cache: dict[tuple[str, int, int, int], Sequence] = {}
    for state in repository.all():
        target_end = min(
            state.episode_time_ms + REVERSAL_5M_RESEARCH_WINDOW_MINUTES * MINUTE_MS,
            as_of_time_ms - (as_of_time_ms % FIVE_MINUTES_MS),
        )
        expected = max(0, (target_end - state.episode_time_ms) // FIVE_MINUTES_MS)
        # A resume must be monotonic. If an older as-of boundary is supplied,
        # already persisted future rows remain authoritative and no provider
        # call or truncation is attempted.
        if existing_counts.get(state.watch_id, 0) >= expected:
            continue
        state_at = _state_resolver(state_history, state.watch_id)
        provider_end = (
            state.episode_time_ms
            + REVERSAL_5M_RESEARCH_WINDOW_MINUTES * MINUTE_MS
        )
        cache_key = (
            state.symbol, state.episode_time_ms, provider_end, as_of_time_ms,
        )
        try:
            raw = raw_window_cache.get(cache_key)
            if raw is None:
                requests += 1
                raw = provider(
                    state.symbol, state.episode_time_ms,
                    provider_end, as_of_time_ms,
                )
                if not isinstance(raw, Sequence) or isinstance(
                    raw, (str, bytes, bytearray)
                ):
                    raise TypeError("Research provider sequence döndürmelidir.")
                raw_window_cache[cache_key] = raw
        # Expected market-data absence is recoverable. Generic RuntimeError is
        # deliberately not swallowed: QuotaEmergencyError derives from it and
        # must fail finalization durably so the run can resume after cooldown.
        except (Micro5mDataUnavailableError, TypeError, ValueError):
            unavailable += 1
            continue
        try:
            rows = build_research_rows(
                state=state, raw_candles=raw, as_of_time_ms=as_of_time_ms,
                state_at=state_at,
            )
            if len(rows) != expected:
                unavailable += 1
            pending_rows.extend(rows)
        except (TypeError, ValueError):
            unavailable += 1
    # One transactional rewrite per recorder pass. Durable identity conflicts
    # deliberately propagate instead of being downgraded to provider outages.
    written, duplicates = store.upsert_many(pending_rows)
    persisted_counts = store.counts_by_watch()
    summary = {
        "episodeCount": len(repository.all()),
        "windowMinutes": REVERSAL_5M_RESEARCH_WINDOW_MINUTES,
        "expectedRowsPerCompleteEpisode": REVERSAL_5M_RESEARCH_WINDOW_MINUTES // 5,
        "providerRequestCount": requests,
        "writtenRowCount": written,
        "duplicateRowCount": duplicates,
        "unavailableEpisodeCount": unavailable,
        "persistedRowCount": sum(persisted_counts.values()),
        "completeEpisodeCount": sum(
            persisted_counts.get(state.watch_id, 0)
            == REVERSAL_5M_RESEARCH_WINDOW_MINUTES // 5
            for state in repository.all()
            if as_of_time_ms >= state.episode_time_ms
            + REVERSAL_5M_RESEARCH_WINDOW_MINUTES * MINUTE_MS
        ),
    }
    _atomic_write(
        store.path.parent / REVERSAL_5M_RESEARCH_SUMMARY_FILENAME,
        (json.dumps(summary, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8"),
    )
    return summary


def build_short_outcome_from_research_path(
    rows: Sequence[Mapping], *, watch_id: str,
    entry_time_ms: int, entry_price: float,
) -> dict[str, object]:
    selected = sorted(
        (row for row in rows if row["watchId"] == watch_id),
        key=lambda row: int(row["analysisTimeMs"]),
    )
    entry_row = next(
        (row for row in selected if int(row["analysisTimeMs"]) == entry_time_ms),
        None,
    )
    if entry_row is None:
        raise ValueError("Arbitrary entry zamanı research path'te kapalı 5m close değil.")
    price = _finite_positive(entry_price, "entry_price")
    if not math.isclose(
        float(entry_row["close"]), price, rel_tol=0.0, abs_tol=1e-12,
    ):
        raise ValueError("Arbitrary entry fiyatı aynı 5m mumun close fiyatıyla uyuşmuyor.")
    raw = [{
        "openTimeMs": int(row["analysisTimeMs"]) - FIVE_MINUTES_MS,
        "closeTimeMs": int(row["analysisTimeMs"]) - 1,
        "open": row["open"], "high": row["high"],
        "low": row["low"], "close": row["close"],
    } for row in selected]
    as_of = max((int(row["analysisTimeMs"]) for row in selected), default=entry_time_ms)
    return build_short_outcome_5m(
        entry_time_ms=entry_time_ms, entry_price=price,
        raw_candles=raw, as_of_time_ms=as_of,
    )
