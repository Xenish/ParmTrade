"""Future-safety guard primitives for live/post-entry feature contracts."""
from __future__ import annotations

from typing import Any

FORBIDDEN_FUTURE_KEYS = frozenset({
    "postEntryResearch",
    "futureLabels",
    "remainingLongMfePct",
    "remainingLongMfe",
    "futureLongMaePct",
    "futureLongMae",
    "futureHighestPrice",
    "futureLowestPrice",
    "futureWorstReturnFromEntryPct",
    "futureBestReturnFromEntryPct",
    "futureGiveback",
    "futureGivebackFromRunningPeakPct",
    "minutesUntilPeak",
    "minutesUntilOriginalLongPeak",
    "addsAnotherLong1Pct",
    "addsAnotherLong2Pct",
    "addsAnotherLong3Pct",
    "futureShortMfe15m",
    "futureShortMae15m",
    "futureShortMfe30m",
    "futureShortMae30m",
    "futureShortMfe1h",
    "futureShortMae1h",
    "futureShortMfe2h",
    "futureShortMae2h",
    "futureShortMfe4h",
    "futureShortMae4h",
    "LONG_EXIT_GOOD",
    "SHORT_CONFIRMED",
    "FLIP_NOW",
})


def find_forbidden_future_paths(value: Any) -> tuple[str, ...]:
    """Return deterministic JSONPath-like locations of forbidden future keys."""
    found: list[str] = []

    def walk(item: Any, path: str) -> None:
        if isinstance(item, dict):
            for key in sorted(item, key=lambda candidate: str(candidate)):
                child = f"{path}.{key}"
                if key in FORBIDDEN_FUTURE_KEYS:
                    found.append(child)
                walk(item[key], child)
        elif isinstance(item, (list, tuple)):
            for index, child_item in enumerate(item):
                walk(child_item, f"{path}[{index}]")

    walk(value, "$")
    return tuple(found)


def assert_future_safe_live_contract(value: Any) -> None:
    paths = find_forbidden_future_paths(value)
    if paths:
        raise ValueError("Future research alanı live contract içine sızdı: " + ", ".join(paths))
