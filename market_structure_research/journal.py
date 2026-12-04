"""Append-only storage journals for schema-2 backtest runs.

The timeline journal is the authoritative point source.  Materialized
``timeline.jsonl`` and lifecycle artifacts are deterministic views and may be
regenerated at controlled boundaries without changing journal bytes.
"""
from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .payload_store import _ContentVerificationCache, canonical_json_bytes


RUN_STORAGE_SCHEMA_VERSION = "2.0"
TIMELINE_JOURNAL_FILENAME = "timeline_journal.jsonl"
TIMELINE_METRICS_FILENAME = "point_checkpoint_metrics.jsonl"
TIMELINE_JOURNAL_LOCK_FILENAME = ".timeline_journal.lock"
RECOVERY_DIRECTORY_NAME = ".recovery"

RECORD_COMPLETED = "COMPLETED"
RECORD_FAILED = "FAILED"
_RECORD_STATUSES = frozenset({RECORD_COMPLETED, RECORD_FAILED})
_DERIVED_RECORD_FIELDS = frozenset({
    "views",
    "lifecycleResults",
    "longLifecycleResults",
    "candidateObservations",
    "lifecycleEvents",
    "retryAttemptHistory",
})
_ENVELOPE_FIELDS = frozenset({
    "journalSchemaVersion",
    "sequence",
    "effectiveTimeUtc",
    "attempt",
    "recordStatus",
    "record",
    "previousEntrySha256",
    "entrySha256",
})


class TimelineJournalError(RuntimeError):
    pass


class TimelineJournalContractError(TimelineJournalError):
    pass


class TimelineJournalCorruptionError(TimelineJournalError):
    pass


@dataclass(frozen=True)
class TimelineJournalReplay:
    timeline: list[dict[str, Any]]
    retry_attempt_history: dict[str, list[dict[str, Any]]]
    envelopes: list[dict[str, Any]]
    recovered_tail_path: Path | None = None


def _entry_hash(envelope_without_hash: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(envelope_without_hash)).hexdigest()


def _validate_sha(value: Any, *, nullable: bool = False) -> None:
    if nullable and value is None:
        return
    if not isinstance(value, str) or len(value) != 64 or any(
        char not in "0123456789abcdef" for char in value
    ):
        raise TimelineJournalContractError("Journal SHA-256 alanı geçersiz.")


def scanner_source_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return the exact journal source record and reject derived duplication."""

    if not isinstance(record, Mapping):
        raise TimelineJournalContractError("Journal record object olmalıdır.")
    mixed = sorted(_DERIVED_RECORD_FIELDS.intersection(record))
    if mixed:
        raise TimelineJournalContractError(
            "Journal scanner record türetilmiş alan içeremez: " + ", ".join(mixed)
        )
    output = copy.deepcopy(dict(record))
    effective_time = output.get("effectiveTimeUtc")
    status = output.get("status")
    if not isinstance(effective_time, str) or not effective_time:
        raise TimelineJournalContractError("Journal record effectiveTimeUtc eksik.")
    if status not in _RECORD_STATUSES:
        raise TimelineJournalContractError("Journal record status geçersiz.")
    return output


class TimelineJournal:
    """Hash-chained, fsync-on-append point journal."""

    _thread_lock = threading.RLock()

    def __init__(self, run_dir: str | Path, *, create: bool = False) -> None:
        self.run_dir = Path(run_dir)
        self.path = self.run_dir / TIMELINE_JOURNAL_FILENAME
        self.metrics_path = self.run_dir / TIMELINE_METRICS_FILENAME
        self.lock_path = self.run_dir / TIMELINE_JOURNAL_LOCK_FILENAME
        self.recovery_root = self.run_dir / RECOVERY_DIRECTORY_NAME
        self._checkpoint_blob_verifications = _ContentVerificationCache()
        if create:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            if not self.path.exists():
                self.path.touch()
                self._fsync_directory(self.run_dir)
        elif not self.path.exists():
            raise TimelineJournalContractError(
                "Storage schema 2.0 timeline journal eksik; Faz 1 run resume/"
                "evaluation desteklenmiyor. Yeni bir backtest başlatın."
            )

    def _locked(self):
        class _Lock:
            def __init__(inner, outer):
                inner.outer = outer
                inner.handle = None

            def __enter__(inner):
                inner.outer.run_dir.mkdir(parents=True, exist_ok=True)
                inner.handle = inner.outer.lock_path.open("a+b")
                fcntl.flock(inner.handle.fileno(), fcntl.LOCK_EX)
                return inner

            def __exit__(inner, exc_type, exc, tb):
                fcntl.flock(inner.handle.fileno(), fcntl.LOCK_UN)
                inner.handle.close()

        return _Lock(self)

    def append(
        self,
        record: Mapping[str, Any],
        *,
        attempt: int | None = None,
        payload_store=None,
    ) -> dict[str, Any]:
        source = scanner_source_record(record)
        if payload_store is not None:
            source = payload_store.compact_copy(source)
            payload_store.validate_references(
                source,
                _content_verification_cache=self._checkpoint_blob_verifications,
            )
        effective_time = source["effectiveTimeUtc"]
        status = source["status"]
        with self._thread_lock, self._locked():
            replay = self._replay_locked(
                recover_tail=True, payload_store=payload_store,
                _content_verification_cache=self._checkpoint_blob_verifications,
            )
            history = replay.retry_attempt_history.get(effective_time, [])
            if history and history[-1]["recordStatus"] == RECORD_COMPLETED:
                raise TimelineJournalContractError(
                    f"COMPLETED journal point supersede edilemez: {effective_time}"
                )
            expected_attempt = len(history) + 1
            if attempt is None:
                attempt = expected_attempt
            if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
                raise TimelineJournalContractError("Journal attempt positive int olmalıdır.")
            if attempt != expected_attempt:
                raise TimelineJournalContractError(
                    f"Journal attempt sırası geçersiz: {effective_time}; "
                    f"expected={expected_attempt}, actual={attempt}"
                )
            if history and history[-1]["recordStatus"] != RECORD_FAILED:
                raise TimelineJournalContractError(
                    "Yalnız FAILED point daha yüksek attempt ile tekrar yazılabilir."
                )
            previous_sha = (
                replay.envelopes[-1]["entrySha256"] if replay.envelopes else None
            )
            base = {
                "journalSchemaVersion": RUN_STORAGE_SCHEMA_VERSION,
                "sequence": len(replay.envelopes) + 1,
                "effectiveTimeUtc": effective_time,
                "attempt": attempt,
                "recordStatus": status,
                "record": source,
                "previousEntrySha256": previous_sha,
            }
            envelope = {**base, "entrySha256": _entry_hash(base)}
            encoded = canonical_json_bytes(envelope) + b"\n"
            with self.path.open("ab") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            self._fsync_directory(self.run_dir)
            return copy.deepcopy(envelope)

    def replay(self, *, recover_tail: bool = True, payload_store=None) -> TimelineJournalReplay:
        with self._thread_lock, self._locked():
            return self._replay_locked(
                recover_tail=recover_tail, payload_store=payload_store
            )

    def _replay_locked(
        self, *, recover_tail: bool, payload_store=None,
        _content_verification_cache: _ContentVerificationCache | None = None,
    ) -> TimelineJournalReplay:
        try:
            raw = self.path.read_bytes()
        except OSError as error:
            raise TimelineJournalCorruptionError(
                f"Timeline journal okunamadı: {error}"
            ) from error
        recovered = None
        if raw and not raw.endswith(b"\n"):
            last_newline = raw.rfind(b"\n")
            prefix_end = last_newline + 1
            tail = raw[prefix_end:]
            if not recover_tail:
                raise TimelineJournalCorruptionError(
                    "Timeline journal son satırı eksik/unterminated."
                )
            self.recovery_root.mkdir(parents=True, exist_ok=True)
            recovered = self.recovery_root / (
                f"timeline_journal_tail_{len(raw):020d}.bin"
            )
            if recovered.exists():
                if recovered.read_bytes() != tail:
                    raise TimelineJournalCorruptionError(
                        "Timeline journal recovery hedefi çakışıyor."
                    )
            else:
                with recovered.open("xb") as handle:
                    handle.write(tail)
                    handle.flush()
                    os.fsync(handle.fileno())
            with self.path.open("r+b") as handle:
                handle.truncate(prefix_end)
                handle.flush()
                os.fsync(handle.fileno())
            self._fsync_directory(self.run_dir)
            self._fsync_directory(self.recovery_root)
            raw = raw[:prefix_end]

        envelopes: list[dict[str, Any]] = []
        previous_sha = None
        attempts: dict[str, list[dict[str, Any]]] = {}
        for line_number, line in enumerate(raw.splitlines(), 1):
            if not line:
                raise TimelineJournalCorruptionError(
                    f"Timeline journal iç boş satır: {line_number}"
                )
            try:
                value = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise TimelineJournalCorruptionError(
                    f"Timeline journal iç satır bozuk: {line_number}: {error}"
                ) from error
            envelope = self._validate_envelope(
                value,
                line_number=line_number,
                previous_sha=previous_sha,
                payload_store=payload_store,
                _content_verification_cache=_content_verification_cache,
            )
            effective_time = envelope["effectiveTimeUtc"]
            history = attempts.setdefault(effective_time, [])
            expected_attempt = len(history) + 1
            if envelope["attempt"] != expected_attempt:
                raise TimelineJournalCorruptionError(
                    f"Timeline journal attempt boşluğu: {effective_time}"
                )
            if history and history[-1]["recordStatus"] != RECORD_FAILED:
                raise TimelineJournalCorruptionError(
                    f"COMPLETED point sonrası retry bulundu: {effective_time}"
                )
            history.append(envelope)
            envelopes.append(envelope)
            previous_sha = envelope["entrySha256"]

        selected = [history[-1] for history in attempts.values()]
        selected.sort(key=lambda item: item["effectiveTimeUtc"])
        timeline = [copy.deepcopy(item["record"]) for item in selected]
        return TimelineJournalReplay(
            timeline=timeline,
            retry_attempt_history=copy.deepcopy(attempts),
            envelopes=copy.deepcopy(envelopes),
            recovered_tail_path=recovered,
        )

    def _validate_envelope(
        self,
        value: Any,
        *,
        line_number: int,
        previous_sha: str | None,
        payload_store=None,
        _content_verification_cache: _ContentVerificationCache | None = None,
    ) -> dict[str, Any]:
        if not isinstance(value, Mapping) or set(value) != _ENVELOPE_FIELDS:
            raise TimelineJournalCorruptionError(
                f"Timeline journal envelope schema bozuk: {line_number}"
            )
        envelope = copy.deepcopy(dict(value))
        if envelope["journalSchemaVersion"] != RUN_STORAGE_SCHEMA_VERSION:
            raise TimelineJournalCorruptionError("Timeline journal schema uyuşmuyor.")
        expected_sequence = line_number
        if envelope["sequence"] != expected_sequence:
            raise TimelineJournalCorruptionError(
                f"Timeline journal sequence boşluğu: expected={expected_sequence}"
            )
        if envelope["previousEntrySha256"] != previous_sha:
            raise TimelineJournalCorruptionError("Timeline journal hash-chain koptu.")
        _validate_sha(envelope["previousEntrySha256"], nullable=True)
        _validate_sha(envelope["entrySha256"])
        source = scanner_source_record(envelope["record"])
        if source["effectiveTimeUtc"] != envelope["effectiveTimeUtc"]:
            raise TimelineJournalCorruptionError(
                "Timeline journal envelope/record effective time uyuşmuyor."
            )
        if source["status"] != envelope["recordStatus"]:
            raise TimelineJournalCorruptionError(
                "Timeline journal envelope/record status uyuşmuyor."
            )
        if envelope["recordStatus"] not in _RECORD_STATUSES:
            raise TimelineJournalCorruptionError("Timeline journal status geçersiz.")
        attempt = envelope["attempt"]
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
            raise TimelineJournalCorruptionError("Timeline journal attempt geçersiz.")
        base = {key: envelope[key] for key in envelope if key != "entrySha256"}
        if _entry_hash(base) != envelope["entrySha256"]:
            raise TimelineJournalCorruptionError("Timeline journal entry SHA uyuşmuyor.")
        if payload_store is not None:
            payload_store.validate_references(
                source, _content_verification_cache=_content_verification_cache
            )
        return envelope

    def append_metrics(self, metrics: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(metrics, Mapping):
            raise TimelineJournalContractError("Checkpoint metrics object olmalıdır.")
        value = copy.deepcopy(dict(metrics))
        _validate_sha(value.get("timelineEntrySha256"))
        status = value.get("metricsStatus")
        if status not in {"COMPLETE", "PARTIAL_METRICS"}:
            raise TimelineJournalContractError("Checkpoint metricsStatus geçersiz.")
        encoded = canonical_json_bytes(value) + b"\n"
        with self._thread_lock, self._locked():
            with self.metrics_path.open("ab") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            self._fsync_directory(self.run_dir)
        return value

    def materialize_timeline(
        self,
        replay: TimelineJournalReplay | None = None,
        *,
        payload_store=None,
    ) -> list[dict[str, Any]]:
        """Build the logical source timeline with retry and timing views."""

        replay = replay or self.replay(payload_store=payload_store)
        metrics_by_sha: dict[str, dict[str, Any]] = {}
        if self.metrics_path.exists():
            try:
                lines = self.metrics_path.read_text(encoding="utf-8").splitlines()
            except OSError as error:
                raise TimelineJournalCorruptionError(
                    f"Checkpoint metrics okunamadı: {error}"
                ) from error
            known = {item["entrySha256"] for item in replay.envelopes}
            for line_number, line in enumerate(lines, 1):
                if not line:
                    raise TimelineJournalCorruptionError(
                        f"Checkpoint metrics iç boş satır: {line_number}"
                    )
                try:
                    metric = json.loads(line)
                except json.JSONDecodeError as error:
                    raise TimelineJournalCorruptionError(
                        f"Checkpoint metrics satırı bozuk: {line_number}"
                    ) from error
                sha = metric.get("timelineEntrySha256")
                _validate_sha(sha)
                if sha not in known:
                    raise TimelineJournalCorruptionError(
                        "Checkpoint metrics bilinmeyen timeline entry'ye bağlı."
                    )
                if sha in metrics_by_sha:
                    raise TimelineJournalCorruptionError(
                        "Timeline entry için birden fazla checkpoint metrics satırı var."
                    )
                metrics_by_sha[sha] = metric
        selected_by_time = {
            item["effectiveTimeUtc"]: item
            for item in (history[-1] for history in replay.retry_attempt_history.values())
        }
        output = []
        for row in replay.timeline:
            value = copy.deepcopy(row)
            envelope = selected_by_time[value["effectiveTimeUtc"]]
            metric = metrics_by_sha.get(envelope["entrySha256"])
            if metric is None:
                value["checkpointMetricsStatus"] = "PARTIAL_METRICS"
            else:
                value["checkpointMetricsStatus"] = metric["metricsStatus"]
                for key, child in metric.items():
                    if key not in {"timelineEntrySha256", "metricsStatus"}:
                        value[key] = copy.deepcopy(child)
                summary = value.setdefault("summary", {})
                for key in (
                    "scanDurationSeconds",
                    "lifecycleRebuildDurationSeconds",
                    "candidateVariantRebuildDurationSeconds",
                    "paretoSelectionRebuildDurationSeconds",
                    "snapshotRebuildDurationSeconds",
                    "tpSlRebuildDurationSeconds",
                    "checkpointDurationSeconds",
                    "postPointProcessingDurationSeconds",
                    "pointWallDurationSeconds",
                ):
                    if key in metric:
                        summary[key] = metric[key]
            value["retryAttemptHistory"] = [
                {
                    "attempt": item["attempt"],
                    "recordStatus": item["recordStatus"],
                    "entrySha256": item["entrySha256"],
                }
                for item in replay.retry_attempt_history[value["effectiveTimeUtc"]]
            ]
            output.append(value)
        return output

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
