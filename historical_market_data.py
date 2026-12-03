"""Run-local raw-candle cache preserving historical endTime/limit windows."""
from __future__ import annotations

from bisect import bisect_right
import copy
from dataclasses import dataclass
import threading
from typing import Callable

DAY_MS = 86_400_000
INTERVALS_MS = {"15m": 900_000, "1h": 3_600_000}


@dataclass(frozen=True)
class _DailySeries:
    day_start_ms: int
    requested_start_ms: int
    candles: tuple
    open_times: tuple[int, ...]


class DailyHistoricalCandleCache:
    """Fetch a UTC day with warm-up once per symbol/timeframe.

    A cache hit requires the exact raw endpoint window, including its latest
    potentially forming candle. The closed-candle filter is applied afterward.
    Missing, gapped or malformed windows fall back to the caller's direct query.
    """

    def __init__(
        self, max_cutoff_time_ms: int, fetcher: Callable, *,
        passthrough_exceptions: tuple[type[BaseException], ...] = (),
    ) -> None:
        if type(max_cutoff_time_ms) is not int or max_cutoff_time_ms < 0:
            raise ValueError("Historical cache cutoff must be a nonnegative integer")
        self.max_cutoff_time_ms = max_cutoff_time_ms
        self.fetcher = fetcher
        self.passthrough_exceptions = passthrough_exceptions
        self._series: dict[tuple[str, str], _DailySeries] = {}
        self._locks: dict[tuple[str, str], threading.Lock] = {}
        self._lock = threading.Lock()

    def get(self, symbol, interval, limit, cutoff_time_ms):
        if (
            not isinstance(symbol, str) or not symbol
            or not isinstance(interval, str) or interval not in INTERVALS_MS
            or type(limit) is not int or not 1 <= limit <= 1500
            or type(cutoff_time_ms) is not int
            or not 0 <= cutoff_time_ms <= self.max_cutoff_time_ms
        ):
            return None
        interval_ms = INTERVALS_MS[interval]
        day_start = cutoff_time_ms - cutoff_time_ms % DAY_MS
        start = max(0, day_start - limit * interval_ms)
        end = min(
            day_start + DAY_MS,
            (self.max_cutoff_time_ms // interval_ms + 1) * interval_ms,
        )
        key = (symbol, interval)
        with self._lock:
            series_lock = self._locks.setdefault(key, threading.Lock())
        with series_lock:
            series = self._series.get(key)
            if (
                series is None or series.day_start_ms != day_start
                or series.requested_start_ms > start
            ):
                series = self._load(symbol, interval, day_start, start, end, interval_ms)
                self._series[key] = series
            stop = bisect_right(series.open_times, cutoff_time_ms)
            begin = max(0, stop - limit)
            opens = series.open_times[begin:stop]
            expected_last = cutoff_time_ms - cutoff_time_ms % interval_ms
            if (
                len(opens) != limit or opens[-1] != expected_last
                or any(right - left != interval_ms for left, right in zip(opens, opens[1:]))
            ):
                return None
            # Match Binance's raw limit first. At a bar boundary the new forming
            # bar occupies a slot even though it is excluded from feature inputs.
            return copy.deepcopy([
                candle for candle in series.candles[begin:stop]
                if int(candle[6]) < cutoff_time_ms
            ])

    def _load(self, symbol, interval, day_start, start, end, interval_ms):
        try:
            raw = self.fetcher(symbol, interval, start, end)
            if not isinstance(raw, list):
                raise ValueError("Historical range response must be a list")
            candles = tuple(copy.deepcopy(raw))
            opens = tuple(int(candle[0]) for candle in candles)
            if any(
                not start <= opened < end or opened % interval_ms
                or int(candle[6]) not in {opened + interval_ms - 1, opened + interval_ms}
                for opened, candle in zip(opens, candles)
            ):
                raise ValueError("Historical range contains malformed candle boundaries")
            if any(right <= left for left, right in zip(opens, opens[1:])):
                raise ValueError("Historical range must be strictly ordered and unique")
        except Exception as error:
            if isinstance(error, self.passthrough_exceptions):
                raise
            candles, opens = (), ()
        return _DailySeries(day_start, start, candles, opens)
