"""Dependency-injected acquisition boundary for Stage-4 collection."""
from __future__ import annotations

import copy
import threading
from dataclasses import dataclass
from typing import Callable, Mapping


class PostEntryAcquisitionError(RuntimeError):
    pass


class PostEntryCollectionRetryableError(PostEntryAcquisitionError):
    pass


class PostEntryCollectionIrrecoverableError(PostEntryAcquisitionError):
    pass


class PostEntryCollectionCancelledError(BaseException):
    """Internal cooperative-cancellation signal; the original cause is re-raised."""


class PostEntryCancellationToken:
    """Thread-safe cancellation state shared by one collection pass."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._cause: BaseException | None = None

    @property
    def cause(self) -> BaseException | None:
        with self._lock:
            return self._cause

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self, cause: BaseException | None = None) -> None:
        with self._lock:
            if self._cause is None and cause is not None:
                self._cause = cause
            self._event.set()

    def raise_if_cancelled(self) -> None:
        if not self._event.is_set():
            return
        cause = self.cause
        raise PostEntryCollectionCancelledError(
            "Post-entry collection cooperative cancellation istendi."
        ) from cause


@dataclass(frozen=True, slots=True)
class PostEntryMarketDataProvider:
    point_in_time_observation: Callable[[str, int], Mapping]
    passthrough_exceptions: tuple[type[BaseException], ...] = ()

    def acquire(self, symbol: str, analysis_time_ms: int) -> dict:
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol non-empty str olmalıdır.")
        if isinstance(analysis_time_ms, bool) or not isinstance(analysis_time_ms, int) or analysis_time_ms < 0:
            raise ValueError("analysis_time_ms non-negative int olmalıdır.")
        try:
            payload = self.point_in_time_observation(symbol, analysis_time_ms)
        except (PostEntryCollectionRetryableError, PostEntryCollectionIrrecoverableError):
            raise
        except Exception as error:
            if isinstance(error, self.passthrough_exceptions):
                raise
            raise PostEntryCollectionRetryableError(
                f"{symbol}@{analysis_time_ms} acquisition başarısız: {error}"
            ) from error
        if not isinstance(payload, Mapping):
            raise PostEntryCollectionRetryableError("Acquisition provider mapping döndürmelidir.")
        return copy.deepcopy(dict(payload))


class FrozenMarketDataProvider(PostEntryMarketDataProvider):
    """Offline provider backed by an immutable symbol/time observation map."""
    __slots__ = ()

    def __init__(self, observations: Mapping[tuple[str, int], Mapping], *, on_acquire: Callable[[str, int], None] | None = None) -> None:
        frozen = {key: copy.deepcopy(dict(value)) for key, value in observations.items()}
        if not frozen or any(not isinstance(key, tuple) or len(key) != 2 for key in frozen):
            raise ValueError("FrozenMarketDataProvider non-empty (symbol,time) map gerektirir.")

        def point_in_time(symbol: str, analysis_time_ms: int) -> Mapping:
            if on_acquire is not None:
                on_acquire(symbol, analysis_time_ms)
            try:
                return frozen[(symbol, analysis_time_ms)]
            except KeyError as error:
                raise PostEntryCollectionIrrecoverableError(
                    f"Frozen observation eksik: {symbol}@{analysis_time_ms}"
                ) from error

        super().__init__(point_in_time)


def acquire_post_entry_observation(
    provider: PostEntryMarketDataProvider, symbol: str, analysis_time_ms: int,
) -> dict:
    if not isinstance(provider, PostEntryMarketDataProvider):
        raise TypeError("provider PostEntryMarketDataProvider olmalıdır.")
    return provider.acquire(symbol, analysis_time_ms)
