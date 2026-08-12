"""Durable idempotent JSONL stores for Stage-4 post-entry research artifacts."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Callable, Mapping

WRITE_WRITTEN = "WRITTEN"
WRITE_ALREADY_WRITTEN = "ALREADY_WRITTEN"


class PostEntryArtifactError(RuntimeError):
    pass


class PostEntryArtifactCorruptionError(PostEntryArtifactError):
    pass


class ArtifactIdentityConflict(PostEntryArtifactError):
    pass


def _canonical_json(payload: Mapping) -> str:
    return json.dumps(
        dict(payload), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


class _JsonlIdentityStore:
    def __init__(
        self,
        path: str | Path,
        *,
        key_field: str,
        validator: Callable[[Mapping], None] | None = None,
    ) -> None:
        self.path = Path(path)
        self.key_field = key_field
        self.validator = validator
        self._canonical_by_key: dict[str, str] = {}
        self._payload_by_key: dict[str, dict] = {}
        self._load_existing()

    def _load_existing(self) -> None:
        if not self.path.exists():
            return
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                for line_number, raw in enumerate(handle, 1):
                    if not raw.strip():
                        raise PostEntryArtifactCorruptionError(
                            f"{self.path.name}:{line_number} boş JSONL satırı içeriyor."
                        )
                    try:
                        payload = json.loads(raw)
                    except json.JSONDecodeError as error:
                        raise PostEntryArtifactCorruptionError(
                            f"{self.path.name}:{line_number} bozuk JSON: {error}"
                        ) from error
                    if not isinstance(payload, dict):
                        raise PostEntryArtifactCorruptionError(
                            f"{self.path.name}:{line_number} root dict olmalıdır."
                        )
                    try:
                        self._validate(payload)
                        key = self._key(payload)
                        canonical = _canonical_json(payload)
                    except (TypeError, ValueError, KeyError) as error:
                        raise PostEntryArtifactCorruptionError(
                            f"{self.path.name}:{line_number} contract bozuk: {error}"
                        ) from error
                    previous = self._canonical_by_key.get(key)
                    if previous is not None:
                        if previous != canonical:
                            raise PostEntryArtifactCorruptionError(
                                f"{self.path.name}:{line_number} duplicate key farklı payload: {key}"
                            )
                        raise PostEntryArtifactCorruptionError(
                            f"{self.path.name}:{line_number} duplicate key: {key}"
                        )
                    self._canonical_by_key[key] = canonical
                    self._payload_by_key[key] = copy.deepcopy(payload)
        except PostEntryArtifactCorruptionError:
            raise
        except (OSError, UnicodeError) as error:
            raise PostEntryArtifactCorruptionError(
                f"{self.path.name} okunamadı: {error}"
            ) from error

    def _key(self, payload: Mapping) -> str:
        value = payload.get(self.key_field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{self.key_field} non-empty str olmalıdır.")
        return value

    def _validate(self, payload: Mapping) -> None:
        if self.validator is not None:
            self.validator(payload)
        # canonical serialization is also the JSON/numeric safety guard.
        _canonical_json(payload)

    def contains(self, key: str) -> bool:
        return key in self._canonical_by_key

    def get(self, key: str) -> dict | None:
        payload = self._payload_by_key.get(key)
        return None if payload is None else copy.deepcopy(payload)

    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._canonical_by_key))

    def payloads_in_file_order(self) -> list[dict]:
        """Return validated rows in their durable insertion order."""
        return [copy.deepcopy(row) for row in self._payload_by_key.values()]

    def __len__(self) -> int:
        return len(self._canonical_by_key)

    def append_if_absent(self, payload: Mapping) -> str:
        if not isinstance(payload, Mapping):
            raise TypeError("artifact payload mapping olmalıdır.")
        self._validate(payload)
        key = self._key(payload)
        canonical = _canonical_json(payload)
        previous = self._canonical_by_key.get(key)
        if previous is not None:
            if previous != canonical:
                raise ArtifactIdentityConflict(
                    f"Aynı {self.key_field} farklı payload ile üretildi: {key}"
                )
            return WRITE_ALREADY_WRITTEN

        self.path.parent.mkdir(parents=True, exist_ok=True)
        encoded = (canonical + "\n").encode("utf-8")
        with self.path.open("ab") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        self._canonical_by_key[key] = canonical
        self._payload_by_key[key] = copy.deepcopy(dict(payload))
        return WRITE_WRITTEN

    def append_many(self, payloads) -> int:
        """Append a deterministic rebuild batch with one durability barrier.

        Offline Stage-5/6 rebuild files are not acknowledged row-by-row. Their
        temporary file can therefore be flushed once before the caller's atomic
        replace, avoiding thousands of redundant fsync calls while retaining
        validation, duplicate detection and crash safety.
        """
        pending: list[tuple[str, str, dict]] = []
        canonical_by_seen = dict(self._canonical_by_key)
        for payload in payloads:
            if not isinstance(payload, Mapping):
                raise TypeError("artifact payload mapping olmalıdır.")
            self._validate(payload)
            key = self._key(payload)
            canonical = _canonical_json(payload)
            if key in canonical_by_seen:
                previous = canonical_by_seen[key]
                if previous == canonical:
                    continue
                raise ArtifactIdentityConflict(
                    f"Aynı {self.key_field} farklı payload ile üretildi: {key}"
                )
            canonical_by_seen[key] = canonical
            pending.append((key, canonical, copy.deepcopy(dict(payload))))
        if not pending:
            self.ensure_exists()
            return 0

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("ab") as handle:
            for _, canonical, _ in pending:
                handle.write((canonical + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        for key, canonical, payload in pending:
            self._canonical_by_key[key] = canonical
            self._payload_by_key[key] = payload
        return len(pending)

    def ensure_exists(self) -> None:
        """Create a durable empty JSONL artifact when zero rows are valid."""
        if self.path.exists():
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("ab") as handle:
            handle.flush()
            os.fsync(handle.fileno())

    @property
    def size_bytes(self) -> int:
        try:
            return self.path.stat().st_size
        except FileNotFoundError:
            return 0


class PostEntryFeatureArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path, *, validator=None) -> None:
        super().__init__(path, key_field="pathSnapshotId", validator=validator)


class PostEntryMarketStructureArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path, *, validator=None) -> None:
        super().__init__(path, key_field="marketStructureRef", validator=validator)
