from __future__ import annotations

import copy
import threading
from collections.abc import Callable
from typing import Any


class HistoricalCandleCache:
    """Run-local range cache with immutable covering-range slices."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._values: dict[tuple[str, str, int, int], list[Any]] = {}
        self._key_locks: dict[tuple[str, str, int, int], threading.Lock] = {}
        self._series_locks: dict[tuple[str, str], threading.Lock] = {}

    @staticmethod
    def key(symbol: str, timeframe: str, requested_start: int, requested_end: int) -> tuple[str, str, int, int]:
        return str(symbol), str(timeframe), int(requested_start), int(requested_end)

    def get(self, symbol: str, timeframe: str, requested_start: int, requested_end: int) -> list[Any] | None:
        key = self.key(symbol, timeframe, requested_start, requested_end)
        with self._lock:
            value = self._values.get(key)
            return None if value is None else copy.deepcopy(value)

    @staticmethod
    def _candle_bounds(value: Any) -> tuple[int, int] | None:
        try:
            if isinstance(value, dict):
                open_time = value.get("openTimeMs", value.get("openTime"))
                close_time = value.get("closeTimeMs", value.get("closeTime"))
            elif hasattr(value, "open_time_ms") and hasattr(
                value, "close_time_ms"
            ):
                open_time = value.open_time_ms
                close_time = value.close_time_ms
            else:
                open_time, close_time = value[0], value[6]
            return int(open_time), int(close_time) + 1
        except (IndexError, TypeError, ValueError):
            return None

    def get_slice(
        self,
        symbol: str,
        timeframe: str,
        requested_start: int,
        requested_end: int,
    ) -> list[Any] | None:
        """Return a causal subrange from the narrowest covering cache entry."""

        requested_key = self.key(
            symbol, timeframe, requested_start, requested_end
        )
        with self._lock:
            exact = self._values.get(requested_key)
            if exact is not None:
                return copy.deepcopy(exact)
            candidates = sorted(
                (
                    (key, value)
                    for key, value in self._values.items()
                    if key[0] == requested_key[0]
                    and key[1] == requested_key[1]
                    and key[2] <= requested_key[2]
                    and key[3] >= requested_key[3]
                ),
                key=lambda item: (
                    item[0][3] - item[0][2], item[0][2], item[0][3]
                ),
            )
            if not candidates:
                return None
            value = copy.deepcopy(candidates[0][1])
        sliced = []
        for candle in value:
            bounds = self._candle_bounds(candle)
            if bounds is None:
                return None
            if requested_key[2] <= bounds[0] and bounds[1] <= requested_key[3]:
                sliced.append(candle)
        return sliced

    def get_or_load(
        self,
        symbol: str,
        timeframe: str,
        requested_start: int,
        requested_end: int,
        loader: Callable[[], list[Any]],
    ) -> list[Any]:
        key = self.key(symbol, timeframe, requested_start, requested_end)
        cached = self.get_slice(*key)
        if cached is not None:
            return cached
        with self._lock:
            key_lock = self._key_locks.setdefault(key, threading.Lock())
        with key_lock:
            cached = self.get_slice(*key)
            if cached is not None:
                return cached
            value = list(loader())
            with self._lock:
                self._values[key] = copy.deepcopy(value)
            return copy.deepcopy(value)

    def get_or_load_incremental(
        self,
        symbol: str,
        timeframe: str,
        requested_start: int,
        requested_end: int,
        loader: Callable[[int, int], list[Any]],
    ) -> list[Any]:
        """Fill only uncovered acquisition intervals and merge deterministically.

        A later live lifecycle usually advances only ``requested_end``.  Exact
        key caching would re-download the entire 30/180-day or listing range on
        every scan.  Cache keys represent ranges already requested (including
        naturally empty portions), so their union can be reused safely while
        only uncovered prefix/suffix/gaps are loaded.
        """

        requested_key = self.key(
            symbol, timeframe, requested_start, requested_end
        )
        if requested_key[3] <= requested_key[2]:
            raise ValueError("Historical cache range must be positive.")
        cached = self.get_slice(*requested_key)
        if cached is not None:
            return cached
        series_key = (requested_key[0], requested_key[1])
        with self._lock:
            series_lock = self._series_locks.setdefault(
                series_key, threading.Lock()
            )
        with series_lock:
            cached = self.get_slice(*requested_key)
            if cached is not None:
                return cached
            with self._lock:
                entries = sorted(
                    (
                        (key, copy.deepcopy(value))
                        for key, value in self._values.items()
                        if key[0] == series_key[0]
                        and key[1] == series_key[1]
                        and key[3] > requested_key[2]
                        and key[2] < requested_key[3]
                    ),
                    key=lambda item: (item[0][2], item[0][3]),
                )

            combined: list[Any] = []
            cursor = requested_key[2]

            def load_gap(start_ms: int, end_ms: int) -> list[Any]:
                interval_ms = {
                    "15m": 15 * 60_000,
                    "1h": 60 * 60_000,
                    "4h": 4 * 60 * 60_000,
                }.get(requested_key[1])
                aligned_start_ms = (
                    start_ms
                    if interval_ms is None
                    else start_ms - start_ms % interval_ms
                )
                if (
                    interval_ms is not None
                    and aligned_start_ms + interval_ms > end_ms
                ):
                    return []
                return list(loader(aligned_start_ms, end_ms))

            for key, values in entries:
                overlap_start = max(requested_key[2], key[2])
                overlap_end = min(requested_key[3], key[3])
                if overlap_start > cursor:
                    combined.extend(load_gap(cursor, overlap_start))
                combined.extend(values)
                cursor = max(cursor, overlap_end)
                if cursor >= requested_key[3]:
                    break
            if cursor < requested_key[3]:
                combined.extend(load_gap(cursor, requested_key[3]))

            by_open: dict[int, Any] = {}
            for candle in combined:
                bounds = self._candle_bounds(candle)
                if bounds is None:
                    raise ValueError(
                        "Historical cache loader returned malformed candle."
                    )
                open_time, close_time = bounds
                if (
                    requested_key[2] <= open_time
                    and close_time <= requested_key[3]
                ):
                    by_open[open_time] = candle
            value = [by_open[key] for key in sorted(by_open)]
            with self._lock:
                self._values[requested_key] = copy.deepcopy(value)
            return copy.deepcopy(value)

    def clear(self) -> None:
        with self._lock:
            self._values.clear()
            self._key_locks.clear()
            self._series_locks.clear()
