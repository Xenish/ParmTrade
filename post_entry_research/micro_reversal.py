"""Episode-aware causal 5m monitoring activated by 15m DECELERATION.

The module owns no 15m thresholds or transitions.  It receives an explicit
DECELERATION episode, observes closed 5m candles, and derives a micro-STALLED
character only after the frozen peak-age/progress checks are satisfied.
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


MINUTE_MS = 60_000
FIVE_MINUTES_MS = 5 * MINUTE_MS
MICRO_PEAK_AGE_MINUTES = 30
MICRO_PEAK_PROGRESS_30M_MAX_PCT_POINTS = 0.5
MICRO_FAST_GIVEBACK_WINDOW_MINUTES = 15

MICRO_REVERSAL_5M_PATH_FILENAME = "micro_reversal_5m_path.jsonl"
MICRO_REVERSAL_WATCH_STATE_FILENAME = "micro_reversal_watch_state.json"
MICRO_REVERSAL_SCHEMA_VERSION = "2.0"
MICRO_REVERSAL_ENGINE_VERSION = "2.1-deceleration-fast-window"

WATCHING = "WATCHING"
TRIGGERED = "TRIGGERED"
EXPIRED = "EXPIRED"
DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
MICRO_WATCH_STATUSES = frozenset({WATCHING, TRIGGERED, EXPIRED, DATA_UNAVAILABLE})

WATCH_OPENED = "OPENED"
WATCH_ALREADY_OPEN = "ALREADY_OPEN"
WATCH_NOT_DECELERATION = "NOT_DECELERATION"
WRITE_WRITTEN = "WRITTEN"
WRITE_ALREADY_WRITTEN = "ALREADY_WRITTEN"

_STATE_FIELDS = {
    "watchId", "lifecycleId", "symbol", "episodeTimeMs", "decelerationPrice",
    "originalLongEntryPrice", "runningPeakPriceAtActivation",
    "runningPeakReturnPctAtActivation", "runningPeakObservedAtActivationMs",
    "microRunningPeakPrice",
    "microRunningPeakReturnPct", "microRunningPeakObservedAtMs", "peakHistory",
    "microStallTimeMs", "lastProcessed5mCloseTime", "latestV02State", "status",
}
_PATH_FIELDS = {
    "watchId", "lifecycleId", "symbol", "episodeTimeMs", "analysisTimeMs",
    "minutesSinceActivation", "originalLongEntryPrice", "currentPrice",
    "currentReturnPct", "microRunningPeakPrice", "microRunningPeakReturnPct",
    "microPeakAgeMinutes", "microPeakProgress30mPctPoints", "microStalled",
    "microStallTimeMs", "givebackPctPoints", "givebackFraction", "v02State",
    "status", "dataQuality",
}


class MicroReversalError(RuntimeError):
    pass


class MicroReversalIdentityConflict(MicroReversalError):
    pass


class MicroReversalStateCorruptionError(MicroReversalError):
    pass


class MicroReversalArtifactCorruptionError(MicroReversalError):
    pass


class Micro5mDataUnavailableError(MicroReversalError):
    """The injected 5m provider could not supply a usable observation."""


def build_watch_id(lifecycle_id: str, episode_time_ms: int) -> str:
    lifecycle = _nonempty(lifecycle_id, "lifecycle_id")
    episode = _timestamp(episode_time_ms, "episode_time_ms")
    return f"{lifecycle}:{episode}"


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


def _canonical_json(payload: Mapping) -> str:
    return json.dumps(
        dict(payload), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(data)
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


@dataclass(frozen=True, slots=True)
class MicroReversalDecelerationEvent:
    lifecycle_id: str
    symbol: str
    episode_time_ms: int
    deceleration_price: float
    original_long_entry_price: float
    running_peak_price_at_activation: float
    running_peak_return_pct_at_activation: float
    running_peak_observed_at_ms: int

    def __post_init__(self) -> None:
        _nonempty(self.lifecycle_id, "lifecycle_id")
        _nonempty(self.symbol, "symbol")
        episode = _timestamp(self.episode_time_ms, "episode_time_ms")
        if episode % FIVE_MINUTES_MS != 0:
            raise ValueError("episode_time_ms 5m sınırına hizalı olmalıdır.")
        price = _positive(self.deceleration_price, "deceleration_price")
        _positive(self.original_long_entry_price, "original_long_entry_price")
        peak = _positive(self.running_peak_price_at_activation, "running_peak_price_at_activation")
        _finite(self.running_peak_return_pct_at_activation, "running_peak_return_pct_at_activation")
        peak_observed_at = _timestamp(
            self.running_peak_observed_at_ms, "running_peak_observed_at_ms"
        )
        if peak_observed_at > episode:
            raise ValueError("Running peak DECELERATION sonrasında gözlenmiş olamaz.")
        if peak + 1e-12 < price:
            raise ValueError("Activation running peak deceleration price altında olamaz.")

    @property
    def watch_id(self) -> str:
        return build_watch_id(self.lifecycle_id, self.episode_time_ms)


def normalize_closed_binance_futures_kline(raw: Mapping | Sequence, *, interval_minutes: int) -> dict[str, object]:
    """Normalize a Binance Futures kline onto a semantic closed-bar boundary.

    Raw Binance payloads may encode close time as boundary-1ms or boundary.
    Scientific identity uses open + interval, never the raw close timestamp.
    """
    if isinstance(interval_minutes, bool) or not isinstance(interval_minutes, int) or interval_minutes <= 0:
        raise TypeError("interval_minutes positive int olmalıdır.")
    label = f"{interval_minutes}m"
    if isinstance(raw, Mapping):
        open_time, close_time = raw.get("openTimeMs"), raw.get("closeTimeMs")
        open_price = raw.get("open")
        high, low, close = raw.get("high"), raw.get("low"), raw.get("close")
        volume = raw.get("volume")
        quote_volume = raw.get("quoteVolume")
        trade_count = raw.get("tradeCount")
        taker_buy_base = raw.get("takerBuyBaseVolume")
        taker_buy_quote = raw.get("takerBuyQuoteVolume")
    elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)):
        if len(raw) < 7:
            raise ValueError(f"{label} Binance candle en az 7 alan içermelidir.")
        open_time, open_price, high, low, close, close_time = (
            raw[0], raw[1], raw[2], raw[3], raw[4], raw[6]
        )
        volume = raw[5] if len(raw) > 5 else None
        quote_volume = raw[7] if len(raw) > 7 else None
        trade_count = raw[8] if len(raw) > 8 else None
        taker_buy_base = raw[9] if len(raw) > 9 else None
        taker_buy_quote = raw[10] if len(raw) > 10 else None
    else:
        raise TypeError(f"{label} candle mapping veya Binance sequence olmalıdır.")

    open_value = _timestamp(int(open_time), f"{label}.openTimeMs")
    close_time_value = _timestamp(int(close_time), f"{label}.closeTimeMs")
    boundary = open_value + interval_minutes * MINUTE_MS
    if close_time_value not in {boundary - 1, boundary}:
        raise ValueError(f"{label} candle genişliği tam {interval_minutes} dakika olmalıdır.")
    high_value = _positive(float(high), f"{label}.high")
    close_value_price = _positive(float(close), f"{label}.close")
    low_value = None if low is None else _positive(float(low), f"{label}.low")
    open_price_value = None if open_price is None else _positive(float(open_price), f"{label}.open")
    if high_value + 1e-12 < close_value_price:
        raise ValueError(f"{label} high close altında olamaz.")
    if open_price_value is not None and high_value + 1e-12 < open_price_value:
        raise ValueError(f"{label} high open altında olamaz.")
    if low_value is not None and (
        low_value > close_value_price + 1e-12
        or low_value > high_value + 1e-12
        or (open_price_value is not None and low_value > open_price_value + 1e-12)
    ):
        raise ValueError(f"{label} low OHLC minimumunun üstünde olamaz.")

    def optional_non_negative(value, name):
        if value is None:
            return None
        number = _finite(float(value), name)
        if number < 0:
            raise ValueError(f"{name} negative olamaz.")
        return number

    trade_count_value = None
    if trade_count is not None:
        if isinstance(trade_count, bool):
            raise TypeError(f"{label}.tradeCount int olmalıdır.")
        trade_count_value = int(trade_count)
        if trade_count_value < 0 or float(trade_count_value) != float(trade_count):
            raise ValueError(f"{label}.tradeCount non-negative int olmalıdır.")

    return {
        "openTimeMs": open_value,
        "rawCloseTimeMs": close_time_value,
        "closeBoundaryMs": boundary,
        "open": open_price_value,
        "high": high_value,
        "low": low_value,
        "close": close_value_price,
        "volume": optional_non_negative(volume, f"{label}.volume"),
        "quoteVolume": optional_non_negative(quote_volume, f"{label}.quoteVolume"),
        "tradeCount": trade_count_value,
        "takerBuyBaseVolume": optional_non_negative(taker_buy_base, f"{label}.takerBuyBaseVolume"),
        "takerBuyQuoteVolume": optional_non_negative(taker_buy_quote, f"{label}.takerBuyQuoteVolume"),
    }


@dataclass(frozen=True, slots=True)
class Closed5mCandle:
    """Canonical closed 5m candle shared by micro and Universal-5m research.

    ``close_time_ms`` preserves the exchange/raw close timestamp for provenance.
    Scientific causal ordering uses ``analysis_time_ms`` / ``close_boundary_ms``
    only, normalizing both Binance conventions (open+5m-1 and open+5m).
    Additive raw fields are optional so existing micro-reversal semantics and
    direct constructors remain backward compatible.
    """

    open_time_ms: int
    close_time_ms: int
    high: float
    close: float
    low: float | None = None
    open: float | None = None
    volume: float | None = None
    quote_volume: float | None = None
    trade_count: int | None = None
    taker_buy_base_volume: float | None = None
    taker_buy_quote_volume: float | None = None

    @property
    def analysis_time_ms(self) -> int:
        return self.open_time_ms + FIVE_MINUTES_MS

    @property
    def close_boundary_ms(self) -> int:
        return self.analysis_time_ms

    @classmethod
    def from_raw(cls, raw: Mapping | Sequence) -> "Closed5mCandle":
        normalized = normalize_closed_binance_futures_kline(raw, interval_minutes=5)
        return cls(
            normalized["openTimeMs"], normalized["rawCloseTimeMs"],
            normalized["high"], normalized["close"], normalized["low"],
            normalized["open"], normalized["volume"], normalized["quoteVolume"],
            normalized["tradeCount"], normalized["takerBuyBaseVolume"],
            normalized["takerBuyQuoteVolume"],
        )



@dataclass(slots=True)
class MicroReversalWatchState:
    watch_id: str
    lifecycle_id: str
    symbol: str
    episode_time_ms: int
    deceleration_price: float
    original_long_entry_price: float
    running_peak_price_at_activation: float
    running_peak_return_pct_at_activation: float
    running_peak_observed_at_activation_ms: int
    micro_running_peak_price: float
    micro_running_peak_return_pct: float
    micro_running_peak_observed_at_ms: int
    peak_history: list[dict[str, object]]
    micro_stall_time_ms: int | None
    last_processed_5m_close_time: int | None
    latest_v02_state: str
    status: str

    @classmethod
    def from_event(cls, event: MicroReversalDecelerationEvent) -> "MicroReversalWatchState":
        entry = float(event.original_long_entry_price)
        derived_peak_return = (
            float(event.running_peak_price_at_activation) / entry - 1.0
        ) * 100.0
        state = cls(
            watch_id=event.watch_id,
            lifecycle_id=event.lifecycle_id,
            symbol=event.symbol,
            episode_time_ms=event.episode_time_ms,
            deceleration_price=float(event.deceleration_price),
            original_long_entry_price=entry,
            running_peak_price_at_activation=float(event.running_peak_price_at_activation),
            running_peak_return_pct_at_activation=float(event.running_peak_return_pct_at_activation),
            running_peak_observed_at_activation_ms=event.running_peak_observed_at_ms,
            micro_running_peak_price=float(event.running_peak_price_at_activation),
            micro_running_peak_return_pct=derived_peak_return,
            micro_running_peak_observed_at_ms=event.running_peak_observed_at_ms,
            peak_history=[{
                "analysisTimeMs": event.running_peak_observed_at_ms,
                "microRunningPeakReturnPct": derived_peak_return,
            }],
            micro_stall_time_ms=None,
            last_processed_5m_close_time=None,
            latest_v02_state="DECELERATION",
            status=WATCHING,
        )
        state.validate()
        return state

    @classmethod
    def from_dict(cls, payload: Mapping) -> "MicroReversalWatchState":
        if not isinstance(payload, Mapping) or set(payload) != _STATE_FIELDS:
            raise ValueError("Micro watch state alan sözleşmesi bozuk.")
        state = cls(
            watch_id=payload["watchId"], lifecycle_id=payload["lifecycleId"],
            symbol=payload["symbol"], episode_time_ms=payload["episodeTimeMs"],
            deceleration_price=payload["decelerationPrice"],
            original_long_entry_price=payload["originalLongEntryPrice"],
            running_peak_price_at_activation=payload["runningPeakPriceAtActivation"],
            running_peak_return_pct_at_activation=payload["runningPeakReturnPctAtActivation"],
            running_peak_observed_at_activation_ms=payload["runningPeakObservedAtActivationMs"],
            micro_running_peak_price=payload["microRunningPeakPrice"],
            micro_running_peak_return_pct=payload["microRunningPeakReturnPct"],
            micro_running_peak_observed_at_ms=payload["microRunningPeakObservedAtMs"],
            peak_history=copy.deepcopy(payload["peakHistory"]),
            micro_stall_time_ms=payload["microStallTimeMs"],
            last_processed_5m_close_time=payload["lastProcessed5mCloseTime"],
            latest_v02_state=payload["latestV02State"], status=payload["status"],
        )
        state.validate()
        return state

    @property
    def next_expected_close_time_ms(self) -> int | None:
        if self.status != WATCHING:
            return None
        return (
            self.episode_time_ms + FIVE_MINUTES_MS
            if self.last_processed_5m_close_time is None
            else self.last_processed_5m_close_time + FIVE_MINUTES_MS
        )

    def immutable_signature(self) -> tuple[object, ...]:
        return (
            self.watch_id, self.lifecycle_id, self.symbol, self.episode_time_ms,
            float(self.deceleration_price), float(self.original_long_entry_price),
            float(self.running_peak_price_at_activation),
            float(self.running_peak_return_pct_at_activation),
            self.running_peak_observed_at_activation_ms,
        )

    def validate(self) -> None:
        if self.watch_id != build_watch_id(self.lifecycle_id, self.episode_time_ms):
            raise ValueError("watchId lifecycleId+episodeTimeMs ile uyuşmuyor.")
        _nonempty(self.symbol, "symbol")
        _positive(self.deceleration_price, "decelerationPrice")
        entry = _positive(self.original_long_entry_price, "originalLongEntryPrice")
        initial_peak = _positive(self.running_peak_price_at_activation, "runningPeakPriceAtActivation")
        _finite(self.running_peak_return_pct_at_activation, "runningPeakReturnPctAtActivation")
        initial_peak_observed_at = _timestamp(
            self.running_peak_observed_at_activation_ms,
            "runningPeakObservedAtActivationMs",
        )
        if initial_peak_observed_at > self.episode_time_ms:
            raise ValueError("Activation running peak zamanı episode sonrasında olamaz.")
        peak = _positive(self.micro_running_peak_price, "microRunningPeakPrice")
        if peak + 1e-12 < initial_peak:
            raise ValueError("Micro peak activation peak altında olamaz.")
        derived = (peak / entry - 1.0) * 100.0
        if not math.isclose(derived, _finite(self.micro_running_peak_return_pct, "microRunningPeakReturnPct"), abs_tol=1e-7, rel_tol=0.0):
            raise ValueError("Micro peak fiyat/getiri sözleşmesi bozuk.")
        observed_at = _timestamp(self.micro_running_peak_observed_at_ms, "microRunningPeakObservedAtMs")
        if observed_at < initial_peak_observed_at:
            raise ValueError("Micro peak observation activation peak zamanından önce olamaz.")
        if self.status not in MICRO_WATCH_STATUSES:
            raise ValueError("Geçersiz micro watch status.")
        _nonempty(self.latest_v02_state, "latestV02State")
        previous_time = None
        for item in self.peak_history:
            if not isinstance(item, Mapping) or set(item) != {
                "analysisTimeMs", "microRunningPeakReturnPct"
            }:
                raise ValueError("peakHistory item sözleşmesi bozuk.")
            time_ms = _timestamp(item["analysisTimeMs"], "peakHistory.analysisTimeMs")
            _finite(item["microRunningPeakReturnPct"], "peakHistory.return")
            if previous_time is not None and time_ms <= previous_time:
                raise ValueError("peakHistory strictly increasing olmalıdır.")
            previous_time = time_ms
        if not self.peak_history or self.peak_history[0]["analysisTimeMs"] != initial_peak_observed_at:
            raise ValueError("peakHistory gerçek activation peak zamanı ile başlamalıdır.")
        last = self.last_processed_5m_close_time
        if last is not None:
            _timestamp(last, "lastProcessed5mCloseTime")
            if last <= self.episode_time_ms or (last - self.episode_time_ms) % FIVE_MINUTES_MS:
                raise ValueError("lastProcessed5mCloseTime 5m episode sırasına uymuyor.")
        if self.micro_stall_time_ms is not None:
            stall = _timestamp(self.micro_stall_time_ms, "microStallTimeMs")
            if stall < initial_peak_observed_at + MICRO_PEAK_AGE_MINUTES * MINUTE_MS:
                raise ValueError("Micro stall 30m peak gözleminden önce olamaz.")

    def to_dict(self) -> dict[str, object]:
        self.validate()
        return {
            "watchId": self.watch_id, "lifecycleId": self.lifecycle_id,
            "symbol": self.symbol, "episodeTimeMs": self.episode_time_ms,
            "decelerationPrice": float(self.deceleration_price),
            "originalLongEntryPrice": float(self.original_long_entry_price),
            "runningPeakPriceAtActivation": float(self.running_peak_price_at_activation),
            "runningPeakReturnPctAtActivation": float(self.running_peak_return_pct_at_activation),
            "runningPeakObservedAtActivationMs": self.running_peak_observed_at_activation_ms,
            "microRunningPeakPrice": float(self.micro_running_peak_price),
            "microRunningPeakReturnPct": float(self.micro_running_peak_return_pct),
            "microRunningPeakObservedAtMs": self.micro_running_peak_observed_at_ms,
            "peakHistory": copy.deepcopy(self.peak_history),
            "microStallTimeMs": self.micro_stall_time_ms,
            "lastProcessed5mCloseTime": self.last_processed_5m_close_time,
            "latestV02State": self.latest_v02_state, "status": self.status,
        }


class MicroReversalWatchRepository:
    def __init__(self, states: Iterable[MicroReversalWatchState] = ()) -> None:
        self._states: dict[str, MicroReversalWatchState] = {}
        for state in states:
            state.validate()
            if state.watch_id in self._states:
                raise MicroReversalIdentityConflict(f"Duplicate watchId: {state.watch_id}")
            self._states[state.watch_id] = state

    def register_deceleration(self, event: MicroReversalDecelerationEvent) -> str:
        candidate = MicroReversalWatchState.from_event(event)
        existing = self._states.get(candidate.watch_id)
        if existing is not None:
            if existing.immutable_signature() != candidate.immutable_signature():
                raise MicroReversalIdentityConflict(f"watchId farklı episode payload ile geldi: {candidate.watch_id}")
            return WATCH_ALREADY_OPEN
        # A new DECELERATION is a new reversal episode. Any unclosed prior watch
        # for the lifecycle is expired, not treated as an identity conflict.
        for state in self._states.values():
            if state.lifecycle_id == candidate.lifecycle_id and state.status == WATCHING:
                state.status = EXPIRED
        self._states[candidate.watch_id] = candidate
        return WATCH_OPENED

    def get(self, watch_id: str) -> MicroReversalWatchState:
        try:
            return self._states[_nonempty(watch_id, "watch_id")]
        except KeyError as error:
            raise KeyError(f"Micro watch bulunamadı: {watch_id}") from error

    def all(self) -> tuple[MicroReversalWatchState, ...]:
        return tuple(self._states[key] for key in sorted(self._states))

    def expire_lifecycle(self, lifecycle_id: str, *, latest_v02_state: str) -> int:
        changed = 0
        for state in self._states.values():
            if state.lifecycle_id == lifecycle_id and state.status == WATCHING:
                state.latest_v02_state = _nonempty(latest_v02_state, "latest_v02_state")
                state.status = EXPIRED
                changed += 1
        return changed

    def update_lifecycle_v02_state(
        self, lifecycle_id: str, state_15m: str, *, expire: bool = False,
    ) -> int:
        changed = 0
        state_name = _nonempty(state_15m, "state_15m")
        for state in self._states.values():
            if state.lifecycle_id != lifecycle_id or state.status != WATCHING:
                continue
            if state.latest_v02_state != state_name:
                state.latest_v02_state = state_name
                changed += 1
            if expire:
                state.status = EXPIRED
                changed += 1
        return changed


def register_15m_deceleration_watch(
    repository: MicroReversalWatchRepository,
    *, state_15m: str, lifecycle_id: str, symbol: str, episode_time_ms: int,
    deceleration_price: float, original_long_entry_price: float,
    running_peak_price_at_activation: float,
    running_peak_return_pct_at_activation: float,
    running_peak_observed_at_ms: int,
) -> str:
    if state_15m != "DECELERATION":
        return WATCH_NOT_DECELERATION
    return repository.register_deceleration(MicroReversalDecelerationEvent(
        lifecycle_id, symbol, episode_time_ms, deceleration_price,
        original_long_entry_price, running_peak_price_at_activation,
        running_peak_return_pct_at_activation, running_peak_observed_at_ms,
    ))


class MicroReversalWatchStateStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> MicroReversalWatchRepository:
        if not self.path.exists():
            return MicroReversalWatchRepository()
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or set(payload) != {"schemaVersion", "engineVersion", "watches"}:
                raise ValueError("Micro state top-level sözleşmesi bozuk.")
            if payload["schemaVersion"] != MICRO_REVERSAL_SCHEMA_VERSION or payload["engineVersion"] != MICRO_REVERSAL_ENGINE_VERSION:
                raise ValueError("Micro state version uyuşmuyor.")
            if not isinstance(payload["watches"], dict):
                raise TypeError("Micro watches mapping olmalıdır.")
            states = []
            for watch_id in sorted(payload["watches"]):
                row = payload["watches"][watch_id]
                if not isinstance(row, Mapping) or row.get("watchId") != watch_id:
                    raise ValueError("watch mapping key/watchId uyuşmuyor.")
                states.append(MicroReversalWatchState.from_dict(row))
            return MicroReversalWatchRepository(states)
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as error:
            raise MicroReversalStateCorruptionError(f"Micro watch state okunamadı: {error}") from error

    def save(self, repository: MicroReversalWatchRepository) -> None:
        payload = {
            "schemaVersion": MICRO_REVERSAL_SCHEMA_VERSION,
            "engineVersion": MICRO_REVERSAL_ENGINE_VERSION,
            "watches": {state.watch_id: state.to_dict() for state in repository.all()},
        }
        _atomic_write(self.path, (_canonical_json(payload) + "\n").encode("utf-8"))


def validate_micro_reversal_path_row(row: Mapping) -> None:
    if not isinstance(row, Mapping) or set(row) != _PATH_FIELDS:
        raise ValueError("Micro path row alan sözleşmesi bozuk.")
    if row["watchId"] != build_watch_id(row["lifecycleId"], row["episodeTimeMs"]):
        raise ValueError("Micro path watchId identity bozuk.")
    _nonempty(row["symbol"], "symbol")
    episode = _timestamp(row["episodeTimeMs"], "episodeTimeMs")
    analysis = _timestamp(row["analysisTimeMs"], "analysisTimeMs")
    minutes = row["minutesSinceActivation"]
    if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes <= 0 or minutes % 5:
        raise ValueError("minutesSinceActivation pozitif 5m katı olmalıdır.")
    if analysis - episode != minutes * MINUTE_MS:
        raise ValueError("Micro path elapsed time bozuk.")
    entry = _positive(row["originalLongEntryPrice"], "originalLongEntryPrice")
    current = _positive(row["currentPrice"], "currentPrice")
    current_return = _finite(row["currentReturnPct"], "currentReturnPct")
    peak = _positive(row["microRunningPeakPrice"], "microRunningPeakPrice")
    peak_return = _finite(row["microRunningPeakReturnPct"], "microRunningPeakReturnPct")
    if not math.isclose(current_return, (current / entry - 1.0) * 100.0, abs_tol=1e-7, rel_tol=0.0):
        raise ValueError("Micro current return bozuk.")
    if not math.isclose(peak_return, (peak / entry - 1.0) * 100.0, abs_tol=1e-7, rel_tol=0.0):
        raise ValueError("Micro peak return bozuk.")
    age = row["microPeakAgeMinutes"]
    if isinstance(age, bool) or not isinstance(age, int) or age < 0:
        raise ValueError("microPeakAgeMinutes non-negative int olmalıdır.")
    progress = row["microPeakProgress30mPctPoints"]
    if progress is not None and _finite(progress, "microPeakProgress30mPctPoints") < -1e-9:
        raise ValueError("Micro peak progress negatif olamaz.")
    if type(row["microStalled"]) is not bool:
        raise TypeError("microStalled bool olmalıdır.")
    stalled_expected = bool(
        age >= MICRO_PEAK_AGE_MINUTES
        and progress is not None
        and progress <= MICRO_PEAK_PROGRESS_30M_MAX_PCT_POINTS
    )
    if row["microStalled"] != stalled_expected:
        raise ValueError("Micro stalled age/progress formülü bozuk.")
    if row["microStalled"] and row["microStallTimeMs"] is None:
        raise ValueError("Stalled row microStallTimeMs gerektirir.")
    giveback = _finite(row["givebackPctPoints"], "givebackPctPoints")
    fraction = row["givebackFraction"]
    if giveback < -1e-9 or (fraction is not None and _finite(fraction, "givebackFraction") < -1e-9):
        raise ValueError("Giveback negatif olamaz.")
    if row["status"] not in MICRO_WATCH_STATUSES:
        raise ValueError("Micro path status geçersiz.")
    if row["status"] == TRIGGERED and not row["microStalled"]:
        raise ValueError("TRIGGERED row micro-stalled olmalıdır.")
    _nonempty(row["v02State"], "v02State")
    if row["dataQuality"] != "COMPLETE":
        raise ValueError("Yalnız gerçek kapalı 5m candle path satırı üretir.")
    _canonical_json(row)


class MicroReversal5mArtifactStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._rows: dict[tuple[str, int], dict] = {}
        self._canonical: dict[tuple[str, int], str] = {}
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
            for number, raw in enumerate(lines, 1):
                if not raw.strip():
                    raise ValueError(f"{number}: boş JSONL satırı")
                row = json.loads(raw)
                validate_micro_reversal_path_row(row)
                key = (str(row["watchId"]), int(row["analysisTimeMs"]))
                if key in self._rows:
                    raise ValueError(f"{number}: duplicate micro path key {key}")
                self._rows[key] = copy.deepcopy(row)
                self._canonical[key] = _canonical_json(row)
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as error:
            raise MicroReversalArtifactCorruptionError(f"Micro path okunamadı: {error}") from error

    def rows(self) -> tuple[dict, ...]:
        return tuple(copy.deepcopy(self._rows[key]) for key in sorted(self._rows))

    def _assert_writable(self) -> None:
        if self._read_only_sealed:
            raise ArtifactCatalogError(
                f"Sealed artifact read-only; append reddedildi: {self.path.name}"
            )

    def append_if_absent(self, row: Mapping) -> str:
        self._assert_writable()
        validate_micro_reversal_path_row(row)
        key = (str(row["watchId"]), int(row["analysisTimeMs"]))
        canonical = _canonical_json(row)
        if key in self._rows:
            if self._canonical[key] != canonical:
                raise MicroReversalIdentityConflict(f"Micro path key farklı payload üretti: {key}")
            return WRITE_ALREADY_WRITTEN
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("ab") as handle:
            handle.write((canonical + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        self._rows[key] = copy.deepcopy(dict(row))
        self._canonical[key] = canonical
        return WRITE_WRITTEN


def _peak_progress_30m(state: MicroReversalWatchState, analysis_time_ms: int) -> float | None:
    reference_time = analysis_time_ms - MICRO_PEAK_AGE_MINUTES * MINUTE_MS
    eligible = [
        item for item in state.peak_history
        if int(item["analysisTimeMs"]) <= reference_time
    ]
    if not eligible:
        return None
    return max(0.0, state.micro_running_peak_return_pct - float(eligible[-1]["microRunningPeakReturnPct"]))


def _build_path_row(
    state: MicroReversalWatchState,
    candle: Closed5mCandle,
    trigger_predicate: Callable[[Mapping], bool] | None,
) -> dict[str, object]:
    analysis = candle.analysis_time_ms
    if candle.high > state.micro_running_peak_price + 1e-12:
        state.micro_running_peak_price = float(candle.high)
        state.micro_running_peak_observed_at_ms = analysis
    state.micro_running_peak_return_pct = (
        state.micro_running_peak_price / state.original_long_entry_price - 1.0
    ) * 100.0
    state.peak_history.append({
        "analysisTimeMs": analysis,
        "microRunningPeakReturnPct": state.micro_running_peak_return_pct,
    })
    progress = _peak_progress_30m(state, analysis)
    age = (analysis - state.micro_running_peak_observed_at_ms) // MINUTE_MS
    stalled = bool(
        age >= MICRO_PEAK_AGE_MINUTES
        and progress is not None
        and progress <= MICRO_PEAK_PROGRESS_30M_MAX_PCT_POINTS
    )
    if stalled and state.micro_stall_time_ms is None:
        state.micro_stall_time_ms = analysis
    current_return = (float(candle.close) / state.original_long_entry_price - 1.0) * 100.0
    giveback = max(0.0, state.micro_running_peak_return_pct - current_return)
    fraction = giveback / state.micro_running_peak_return_pct if state.micro_running_peak_return_pct > 0.0 else None
    state.last_processed_5m_close_time = analysis
    row = {
        "watchId": state.watch_id, "lifecycleId": state.lifecycle_id,
        "symbol": state.symbol, "episodeTimeMs": state.episode_time_ms,
        "analysisTimeMs": analysis,
        "minutesSinceActivation": (analysis - state.episode_time_ms) // MINUTE_MS,
        "originalLongEntryPrice": float(state.original_long_entry_price),
        "currentPrice": float(candle.close), "currentReturnPct": current_return,
        "microRunningPeakPrice": float(state.micro_running_peak_price),
        "microRunningPeakReturnPct": float(state.micro_running_peak_return_pct),
        "microPeakAgeMinutes": age,
        "microPeakProgress30mPctPoints": progress,
        "microStalled": stalled, "microStallTimeMs": state.micro_stall_time_ms,
        "givebackPctPoints": giveback, "givebackFraction": fraction,
        "v02State": state.latest_v02_state, "status": WATCHING,
        "dataQuality": "COMPLETE",
    }
    if trigger_predicate is not None and bool(trigger_predicate(copy.deepcopy(row))):
        state.status = TRIGGERED
        row["status"] = TRIGGERED
    validate_micro_reversal_path_row(row)
    state.validate()
    return row


def process_closed_5m_candles(
    state: MicroReversalWatchState,
    raw_candles: Sequence[Mapping | Sequence],
    *, as_of_time_ms: int,
    trigger_predicate: Callable[[Mapping], bool] | None = None,
) -> list[dict[str, object]]:
    as_of = _timestamp(as_of_time_ms, "as_of_time_ms")
    if state.status != WATCHING:
        return []
    by_analysis: dict[int, Closed5mCandle] = {}
    for raw in raw_candles:
        candle = Closed5mCandle.from_raw(raw)
        analysis = candle.analysis_time_ms
        if analysis <= state.episode_time_ms or analysis > as_of:
            continue
        previous = by_analysis.get(analysis)
        if previous is not None and previous != candle:
            raise ValueError("Aynı 5m close zamanı farklı candle içeriyor.")
        by_analysis[analysis] = candle
    rows: list[dict[str, object]] = []
    while state.status == WATCHING:
        expected = state.next_expected_close_time_ms
        if expected is None or expected > as_of or expected not in by_analysis:
            break
        row = _build_path_row(state, by_analysis[expected], trigger_predicate)
        if (
            state.status == WATCHING
            and state.micro_stall_time_ms is not None
            and expected >= state.micro_stall_time_ms
            + MICRO_FAST_GIVEBACK_WINDOW_MINUTES * MINUTE_MS
        ):
            state.status = EXPIRED
            row["status"] = EXPIRED
            validate_micro_reversal_path_row(row)
            state.validate()
        rows.append(row)
    return rows


def reconcile_watch_state_from_artifact(
    repository: MicroReversalWatchRepository,
    rows: Iterable[Mapping],
) -> bool:
    changed = False
    for row in sorted(rows, key=lambda value: (str(value["watchId"]), int(value["analysisTimeMs"]))):
        validate_micro_reversal_path_row(row)
        try:
            state = repository.get(str(row["watchId"]))
        except KeyError as error:
            raise MicroReversalStateCorruptionError("Micro path watch state olmadan bulundu.") from error
        analysis = int(row["analysisTimeMs"])
        if state.last_processed_5m_close_time is not None and analysis <= state.last_processed_5m_close_time:
            continue
        expected = state.next_expected_close_time_ms
        if analysis != expected:
            raise MicroReversalArtifactCorruptionError("Micro path episode 5m sırasını atlıyor.")
        state.micro_running_peak_price = float(row["microRunningPeakPrice"])
        state.micro_running_peak_return_pct = float(row["microRunningPeakReturnPct"])
        # Rebuild observed-at from age because path rows intentionally avoid raw candle internals.
        state.micro_running_peak_observed_at_ms = analysis - int(row["microPeakAgeMinutes"]) * MINUTE_MS
        state.peak_history.append({
            "analysisTimeMs": analysis,
            "microRunningPeakReturnPct": float(row["microRunningPeakReturnPct"]),
        })
        state.micro_stall_time_ms = row["microStallTimeMs"]
        state.last_processed_5m_close_time = analysis
        state.latest_v02_state = str(row["v02State"])
        state.status = str(row["status"])
        state.validate()
        changed = True
    return changed


@dataclass(frozen=True, slots=True)
class MicroReversalCycleResult:
    opened_watch_count: int
    provider_request_count: int
    written_row_count: int
    duplicate_row_count: int
    provider_unavailable_count: int


Micro5mProvider = Callable[[str, int, int, int], Sequence[Mapping | Sequence]]


def run_micro_reversal_watch_cycle(
    *, repository: MicroReversalWatchRepository,
    state_store: MicroReversalWatchStateStore,
    artifact_store: MicroReversal5mArtifactStore,
    deceleration_events: Iterable[MicroReversalDecelerationEvent],
    provider: Micro5mProvider, as_of_time_ms: int,
    trigger_predicate: Callable[[Mapping], bool] | None = None,
) -> MicroReversalCycleResult:
    as_of = _timestamp(as_of_time_ms, "as_of_time_ms")
    opened = 0
    for event in deceleration_events:
        if repository.register_deceleration(event) == WATCH_OPENED:
            opened += 1
    if opened:
        state_store.save(repository)
    reconciled = reconcile_watch_state_from_artifact(repository, artifact_store.rows())
    requests = written = duplicates = unavailable = 0
    changed = reconciled
    for state in repository.all():
        expected = state.next_expected_close_time_ms
        if expected is None or expected > as_of:
            continue
        requests += 1
        try:
            fetch_start = (
                state.episode_time_ms
                if state.last_processed_5m_close_time is None
                else state.last_processed_5m_close_time
            )
            raw = provider(state.symbol, fetch_start, as_of, as_of)
            if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)):
                raise Micro5mDataUnavailableError("5m provider sequence döndürmelidir.")
            rows = process_closed_5m_candles(
                state, raw, as_of_time_ms=as_of, trigger_predicate=trigger_predicate
            )
        except (Micro5mDataUnavailableError, TypeError, ValueError):
            rows = []
            unavailable += 1
        for row in rows:
            result = artifact_store.append_if_absent(row)
            written += result == WRITE_WRITTEN
            duplicates += result == WRITE_ALREADY_WRITTEN
            changed = True
    if changed:
        state_store.save(repository)
    return MicroReversalCycleResult(opened, requests, written, duplicates, unavailable)
