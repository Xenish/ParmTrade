"""Durable idempotent JSONL stores for Stage-4 post-entry research artifacts."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Callable, Mapping

from artifact_catalog import artifact_exists, open_artifact_text, resolve_artifact_path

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
        self._sealed_read_only = False
        self._load_existing()

    def _load_existing(self) -> None:
        if not artifact_exists(self.path):
            return
        read_path = resolve_artifact_path(self.path, require_exists=True)
        self._sealed_read_only = read_path != self.path
        try:
            with open_artifact_text(read_path, resolve=False) as handle:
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
        if self._sealed_read_only:
            raise ArtifactIdentityConflict(
                f"Sealed completed artifact read-only: {self.path.name}"
            )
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
        if self._sealed_read_only:
            raise ArtifactIdentityConflict(
                f"Sealed completed artifact read-only: {self.path.name}"
            )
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
        if self._sealed_read_only or artifact_exists(self.path):
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("ab") as handle:
            handle.flush()
            os.fsync(handle.fileno())

    @property
    def size_bytes(self) -> int:
        try:
            return resolve_artifact_path(self.path, require_exists=True).stat().st_size
        except (FileNotFoundError, RuntimeError):
            return 0


class PostEntryFeatureArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path, *, validator=None, payload_store=None) -> None:
        self.payload_store = payload_store
        self.semantic_validator = validator

        def storage_aware_validator(payload):
            if self.payload_store is None:
                if validator is not None:
                    validator(payload)
                return
            self.payload_store.validate_references(payload)
            if validator is not None:
                validator(self.payload_store.hydrate_copy(payload))

        super().__init__(
            path,
            key_field="pathSnapshotId",
            validator=storage_aware_validator,
        )

    def _compact(self, payload: Mapping) -> dict:
        if self.payload_store is None:
            return copy.deepcopy(dict(payload))
        return self.payload_store.compact_copy(payload)

    def _hydrate(self, payload: Mapping) -> dict:
        if self.payload_store is None:
            return copy.deepcopy(dict(payload))
        return self.payload_store.hydrate_copy(payload)

    def append_if_absent(self, payload: Mapping) -> str:
        if self.payload_store is not None and self.semantic_validator is not None:
            self.semantic_validator(payload)
        return super().append_if_absent(self._compact(payload))

    def append_many(self, payloads) -> int:
        compact = []
        for payload in payloads:
            if self.payload_store is not None and self.semantic_validator is not None:
                self.semantic_validator(payload)
            compact.append(self._compact(payload))
        return super().append_many(compact)

    def get(self, key: str) -> dict | None:
        payload = super().get(key)
        return None if payload is None else self._hydrate(payload)

    def payloads_in_file_order(self) -> list[dict]:
        return [self._hydrate(row) for row in super().payloads_in_file_order()]

    def compact_payloads_in_file_order(self) -> list[dict]:
        return super().payloads_in_file_order()


class PostEntryMarketStructureArtifactStore(_JsonlIdentityStore):
    def __init__(self, path: str | Path, *, validator=None, payload_store=None) -> None:
        self.payload_store = payload_store
        self.semantic_validator = validator

        def storage_aware_validator(payload):
            if self.payload_store is None:
                if validator is not None:
                    validator(payload)
                return
            ref = payload.get("dataRef") if isinstance(payload, Mapping) else None
            if ref is None or "data" in payload:
                raise PostEntryArtifactCorruptionError(
                    "Referanslı Stage-4 raw index yalnız dataRef taşımalıdır."
                )
            # Resume/preflight checks every referenced blob fail-closed but does
            # not fill the hydration cache or retain the decoded object.
            self.payload_store.validate_ref_integrity(ref)

        super().__init__(
            path,
            key_field="marketStructureRef",
            validator=storage_aware_validator,
        )

    def _compact(self, payload: Mapping) -> dict:
        if self.payload_store is None:
            return copy.deepcopy(dict(payload))
        if "data" in payload and "dataRef" in payload:
            raise ValueError("Stage-4 raw row data ve dataRef birlikte taşıyamaz.")
        return self.payload_store.compact_stage4_raw_record(payload)

    def _hydrate(self, payload: Mapping) -> dict:
        if self.payload_store is None:
            return copy.deepcopy(dict(payload))
        return self.payload_store.hydrate_stage4_raw_record(payload)

    def append_if_absent(self, payload: Mapping) -> str:
        if self.payload_store is not None and self.semantic_validator is not None:
            self.semantic_validator(payload)
        return super().append_if_absent(self._compact(payload))

    def append_many(self, payloads) -> int:
        compact = []
        for payload in payloads:
            if self.payload_store is not None and self.semantic_validator is not None:
                self.semantic_validator(payload)
            compact.append(self._compact(payload))
        return super().append_many(compact)

    def get(self, key: str) -> dict | None:
        payload = super().get(key)
        if payload is None:
            return None
        hydrated = self._hydrate(payload)
        if self.semantic_validator is not None:
            self.semantic_validator(hydrated)
        return hydrated

    def payloads_in_file_order(self) -> list[dict]:
        output = []
        for row in super().payloads_in_file_order():
            hydrated = self._hydrate(row)
            if self.semantic_validator is not None:
                self.semantic_validator(hydrated)
            output.append(hydrated)
        return output

    def compact_payloads_in_file_order(self) -> list[dict]:
        return super().payloads_in_file_order()
