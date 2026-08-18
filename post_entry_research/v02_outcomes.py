"""Durable 5m-basis SHORT outcomes for every frozen V0.2 FAST_GIVEBACK.

This module adds no signal, state, threshold or entry rule.  It receives the
already-produced V0.2 events and evaluates their fixed timestamp/price with the
same 5m outcome engine used by MICRO_FAST_GIVEBACK.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from artifact_catalog import artifact_exists, open_artifact_text, resolve_artifact_path, ArtifactCatalogError
from typing import Iterable, Mapping

from .micro_fast_giveback import (
    COMPARISON_BASIS_5M,
    OUTCOME_COMPLETE,
    OUTCOME_DATA_UNAVAILABLE,
    V02FastGivebackEvent,
    build_short_outcome_5m,
    empty_short_outcome,
    validate_short_outcome,
)
from .micro_reversal import (
    FIVE_MINUTES_MS,
    MINUTE_MS,
    Micro5mDataUnavailableError,
    Micro5mProvider,
    build_watch_id,
)


V02_REVERSAL_5M_OUTCOMES_FILENAME = "v02_reversal_5m_outcomes.jsonl"
V02_OUTCOME_SCHEMA_VERSION = "1.0"
V02_OUTCOME_ENGINE_VERSION = "1.0-existing-5m-outcome"

WRITE_WRITTEN = "WRITTEN"
WRITE_ALREADY_WRITTEN = "ALREADY_WRITTEN"
WRITE_UPDATED = "UPDATED"

_FIELDS = {
    "schemaVersion", "engineVersion", "watchId", "lifecycleId", "symbol",
    "episodeTimeMs", "v02SignalTimeMs", "v02EntryPrice", "comparisonBasis",
    "v02Outcome",
}
_IMMUTABLE_FIELDS = tuple(sorted(_FIELDS - {"v02Outcome"}))


class V02OutcomeArtifactError(RuntimeError):
    pass


class V02OutcomeArtifactCorruptionError(V02OutcomeArtifactError):
    pass


class V02OutcomeIdentityConflict(V02OutcomeArtifactError):
    pass


def _canonical(payload: Mapping) -> str:
    return json.dumps(
        dict(payload), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def _atomic_write_jsonl(path: Path, rows: Iterable[Mapping]) -> None:
    payload = "".join(
        json.dumps(dict(row), ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"
        for row in rows
    ).encode("utf-8")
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


def build_v02_outcome_row(event: V02FastGivebackEvent) -> dict[str, object]:
    row = {
        "schemaVersion": V02_OUTCOME_SCHEMA_VERSION,
        "engineVersion": V02_OUTCOME_ENGINE_VERSION,
        "watchId": event.watch_id,
        "lifecycleId": event.lifecycle_id,
        "symbol": event.symbol,
        "episodeTimeMs": event.episode_time_ms,
        "v02SignalTimeMs": event.signal_time_ms,
        "v02EntryPrice": float(event.entry_price),
        "comparisonBasis": COMPARISON_BASIS_5M,
        "v02Outcome": empty_short_outcome(event.signal_time_ms, event.entry_price),
    }
    validate_v02_outcome_row(row)
    return row


def validate_v02_outcome_row(row: Mapping) -> None:
    if set(row) != _FIELDS:
        raise ValueError(f"V0.2 outcome alanları bozuk: {sorted(set(row) ^ _FIELDS)}")
    if row["schemaVersion"] != V02_OUTCOME_SCHEMA_VERSION:
        raise ValueError("V0.2 outcome schemaVersion desteklenmiyor.")
    if row["engineVersion"] != V02_OUTCOME_ENGINE_VERSION:
        raise ValueError("V0.2 outcome engineVersion desteklenmiyor.")
    event = V02FastGivebackEvent(
        watch_id=row["watchId"], lifecycle_id=row["lifecycleId"],
        symbol=row["symbol"], episode_time_ms=row["episodeTimeMs"],
        signal_time_ms=row["v02SignalTimeMs"], entry_price=row["v02EntryPrice"],
    )
    if event.watch_id != build_watch_id(event.lifecycle_id, event.episode_time_ms):
        raise ValueError("V0.2 outcome watch identity bozuk.")
    if row["comparisonBasis"] != COMPARISON_BASIS_5M:
        raise ValueError("V0.2 outcome comparisonBasis 5M_CANDLES olmalıdır.")
    validate_short_outcome(row["v02Outcome"])
    if (
        row["v02Outcome"]["entryTimeMs"] != event.signal_time_ms
        or float(row["v02Outcome"]["entryPrice"]) != float(event.entry_price)
    ):
        raise ValueError("V0.2 outcome entry identity uyuşmuyor.")


class V02Reversal5mOutcomeStore:
    """One atomically rewritten outcome record per V0.2 watch episode."""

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
            for number, raw in enumerate(lines, 1):
                if not raw.strip():
                    raise ValueError(f"{number}: boş V0.2 outcome JSONL satırı")
                row = json.loads(raw)
                validate_v02_outcome_row(row)
                watch_id = str(row["watchId"])
                if watch_id in self._rows:
                    raise ValueError(f"{number}: duplicate watchId {watch_id}")
                self._rows[watch_id] = copy.deepcopy(row)
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as error:
            raise V02OutcomeArtifactCorruptionError(
                f"V0.2 5m outcome artifact okunamadı: {error}"
            ) from error

    def _assert_writable(self) -> None:
        if self._read_only_sealed:
            raise ArtifactCatalogError(
                f"Sealed artifact read-only; write reddedildi: {self.path.name}"
            )

    def _flush(self) -> None:
        self._assert_writable()
        _atomic_write_jsonl(self.path, (self._rows[key] for key in sorted(self._rows)))

    def rows(self) -> tuple[dict, ...]:
        return tuple(copy.deepcopy(self._rows[key]) for key in sorted(self._rows))

    def get(self, watch_id: str) -> dict | None:
        row = self._rows.get(watch_id)
        return None if row is None else copy.deepcopy(row)

    def append_event_if_absent(self, event: V02FastGivebackEvent) -> str:
        self._assert_writable()
        row = build_v02_outcome_row(event)
        existing = self._rows.get(event.watch_id)
        if existing is not None:
            for field in _IMMUTABLE_FIELDS:
                if existing[field] != row[field]:
                    raise V02OutcomeIdentityConflict(
                        f"Aynı watch episode farklı V0.2 event içeriyor: {event.watch_id}/{field}"
                    )
            return WRITE_ALREADY_WRITTEN
        self._rows[event.watch_id] = row
        self._flush()
        return WRITE_WRITTEN

    def replace_outcome(self, row: Mapping) -> str:
        self._assert_writable()
        validate_v02_outcome_row(row)
        watch_id = str(row["watchId"])
        existing = self._rows.get(watch_id)
        if existing is None:
            raise KeyError(f"V0.2 outcome bulunamadı: {watch_id}")
        for field in _IMMUTABLE_FIELDS:
            if existing[field] != row[field]:
                raise V02OutcomeIdentityConflict(
                    f"Immutable V0.2 outcome alanı değişti: {watch_id}/{field}"
                )
        if _canonical(existing) == _canonical(row):
            return WRITE_ALREADY_WRITTEN
        self._rows[watch_id] = copy.deepcopy(dict(row))
        self._flush()
        return WRITE_UPDATED


def evaluate_v02_outcomes(
    *, store: V02Reversal5mOutcomeStore, provider: Micro5mProvider,
    as_of_time_ms: int,
) -> int:
    """Evaluate every registered V0.2 event on the existing 5m outcome basis."""
    updated = 0
    for original in store.rows():
        outcome = original["v02Outcome"]
        if outcome["status"] in {OUTCOME_COMPLETE, OUTCOME_DATA_UNAVAILABLE}:
            continue
        entry_time = int(original["v02SignalTimeMs"])
        if as_of_time_ms < entry_time + FIVE_MINUTES_MS:
            continue
        try:
            raw = provider(
                original["symbol"], entry_time,
                entry_time + 120 * MINUTE_MS, as_of_time_ms,
            )
            replacement = build_short_outcome_5m(
                entry_time_ms=entry_time,
                entry_price=original["v02EntryPrice"],
                raw_candles=raw,
                as_of_time_ms=as_of_time_ms,
            )
        except (Micro5mDataUnavailableError, TypeError, ValueError):
            replacement = build_short_outcome_5m(
                entry_time_ms=entry_time,
                entry_price=original["v02EntryPrice"],
                raw_candles=(),
                as_of_time_ms=as_of_time_ms,
            )
        row = copy.deepcopy(original)
        row["v02Outcome"] = replacement
        if store.replace_outcome(row) == WRITE_UPDATED:
            updated += 1
    return updated


def run_v02_outcome_cycle(
    *, store: V02Reversal5mOutcomeStore,
    events: Iterable[V02FastGivebackEvent], provider: Micro5mProvider,
    as_of_time_ms: int,
) -> tuple[int, int]:
    written = 0
    for event in events:
        if store.append_event_if_absent(event) == WRITE_WRITTEN:
            written += 1
    return written, evaluate_v02_outcomes(
        store=store, provider=provider, as_of_time_ms=as_of_time_ms
    )
