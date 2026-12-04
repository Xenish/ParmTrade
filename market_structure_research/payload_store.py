"""Content-addressed Zstandard storage for heavy research payloads.

The store is a persistence boundary only. Scanner/decision code keeps using
ordinary Python mappings; durable artifacts replace known heavy payloads with
small immutable references and hydrate them only for consumers that need the
full semantic value.
"""
from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import re
import threading
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import zstandard as zstd

from artifact_catalog import open_artifact_binary, open_artifact_text


STORAGE_SCHEMA_VERSION = "2.0"
PAYLOAD_REF_SCHEMA_VERSION = "1.0"
PAYLOAD_STORE_IMPLEMENTATION_VERSION = "2.0.0"
CANONICAL_JSON_VERSION = "canonical-json-v1"
STORAGE_CODEC = "zstd"
STORAGE_CODEC_LEVEL = 6
STORE_DIRECTORY_NAME = "research_payload_store"
STORE_MANIFEST_FILENAME = "manifest.json"
STORE_MANIFEST_JOURNAL_FILENAME = "manifest_journal.jsonl"
STORE_MANIFEST_JOURNAL_SCHEMA_VERSION = "2.0"
DEFAULT_CACHE_BYTES = 256 * 1024 * 1024
HEAVY_PAYLOAD_MIN_RAW_BYTES = 4 * 1024

_EXTERNALIZED_FIELDS = {
    "marketStructureResearch": (
        "marketStructureResearchRef", "marketStructureResearch", 0,
    ),
    "marketStructure": (
        "marketStructurePayloadRef", "marketStructure", HEAVY_PAYLOAD_MIN_RAW_BYTES,
    ),
    "targetAwareStructure": (
        "targetAwareStructureRef", "targetAwareStructure", HEAVY_PAYLOAD_MIN_RAW_BYTES,
    ),
    "downsideTargetAwareStructure": (
        "downsideTargetAwareStructureRef", "downsideTargetAwareStructure",
        HEAVY_PAYLOAD_MIN_RAW_BYTES,
    ),
}
_REF_TO_EXTERNALIZED_FIELD = {
    ref_key: (field, payload_kind)
    for field, (ref_key, payload_kind, _) in _EXTERNALIZED_FIELDS.items()
}


def _should_externalize(field: str, child: Mapping, minimum_bytes: int) -> bool:
    if field == "marketStructureResearch":
        # Avoid treating the artifactStorage contract's own field registry (or
        # unrelated metadata) as a research payload merely because it uses the
        # same descriptive key.
        return bool(
            "marketStructureResearchVersion" in child
            or "productionConsumersAllowed" in child
            or "decisionImpact" in child
            or "status" in child
        )
    return len(canonical_json_bytes(child)) >= minimum_bytes

_REF_KEYS = frozenset({
    "storageSchemaVersion", "payloadKind", "sha256", "codec",
    "rawBytes", "compressedBytes",
})

_SERIALIZED_REF_PATTERN = re.compile(
    rb'"(?P<key>marketStructureResearchRef|marketStructurePayloadRef|'
    rb'targetAwareStructureRef|downsideTargetAwareStructureRef|dataRef|'
    rb'initialSnapshotCoreRef|marketPanelChunkRef)"'
    rb'\s*:\s*(?P<ref>\{[^{}]{1,4096}\})'
)
_SERIALIZED_REF_OVERLAP_BYTES = 8192


class PayloadStoreError(RuntimeError):
    pass


class PayloadStoreContractError(PayloadStoreError):
    pass


class PayloadStoreCorruptionError(PayloadStoreError):
    pass


class LazyHydratedMappingView(Mapping):
    """Read-only mapping that hydrates only the requested top-level subtree."""

    def __init__(self, source: Mapping[str, Any], payload_store: "ResearchPayloadStore"):
        self._source = source
        self._payload_store = payload_store

    def __getitem__(self, key):
        return self._payload_store.hydrate_copy(self._source[key])

    def __iter__(self):
        return iter(self._source)

    def __len__(self):
        return len(self._source)


def canonical_json_bytes(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise PayloadStoreContractError(
            f"Research payload canonical JSON'a çevrilemedi: {error}"
        ) from error


def artifact_storage_contract() -> dict[str, Any]:
    return {
        "storageImplementationVersion": PAYLOAD_STORE_IMPLEMENTATION_VERSION,
        "storageSchemaVersion": STORAGE_SCHEMA_VERSION,
        "canonicalJsonVersion": CANONICAL_JSON_VERSION,
        "codec": STORAGE_CODEC,
        "codecVersionConstraint": ">=0.23,<1",
        "compressionLevel": STORAGE_CODEC_LEVEL,
        "frameChecksum": True,
        "frameContentSize": True,
        "storeDirectory": STORE_DIRECTORY_NAME,
        "manifestFile": f"{STORE_DIRECTORY_NAME}/{STORE_MANIFEST_FILENAME}",
        "manifestJournalFile": (
            f"{STORE_DIRECTORY_NAME}/{STORE_MANIFEST_JOURNAL_FILENAME}"
        ),
        "manifestJournalSchemaVersion": STORE_MANIFEST_JOURNAL_SCHEMA_VERSION,
        "manifestPersistence": "APPEND_ONLY_DELTA_WITH_BOUNDARY_MATERIALIZATION",
        "legacyInlineSupported": False,
        "mixedInlineAndReferenceAllowed": False,
        "heavyPayloadMinimumRawBytes": HEAVY_PAYLOAD_MIN_RAW_BYTES,
        "externalizedFields": {
            field: {"refField": ref_key, "payloadKind": payload_kind}
            for field, (ref_key, payload_kind, _) in _EXTERNALIZED_FIELDS.items()
        },
        "chunkedArtifactRefs": {
            "preEntryMarketPanel": {
                "refField": "marketPanelChunkRef",
                "payloadKind": "preEntryMarketPanelChunk",
                "grouping": "EFFECTIVE_TIME",
            }
        },
    }


ARTIFACT_STORAGE_CONTRACT_HASH = hashlib.sha256(
    canonical_json_bytes(artifact_storage_contract())
).hexdigest()


def validate_artifact_storage_contract(value: Any) -> None:
    expected = artifact_storage_contract()
    if not isinstance(value, Mapping):
        raise PayloadStoreContractError(
            "Bu run referanslı artifactStorage metadata içermiyor; legacy inline "
            "run in-place resume desteklenmiyor. Yeni bir backtest başlatın."
        )
    mismatches = [
        key for key, expected_value in expected.items()
        if value.get(key) != expected_value
    ]
    if mismatches:
        raise PayloadStoreContractError(
            "Resume artifactStorage sözleşmesi uyuşmuyor: "
            + ", ".join(sorted(mismatches))
        )


def is_payload_ref(value: Any, *, payload_kind: str | None = None) -> bool:
    return (
        isinstance(value, Mapping)
        and set(value) == _REF_KEYS
        and value.get("storageSchemaVersion") == PAYLOAD_REF_SCHEMA_VERSION
        and value.get("codec") == STORAGE_CODEC
        and (payload_kind is None or value.get("payloadKind") == payload_kind)
    )


def write_json_atomic(
    path: str | Path,
    value: Any,
    *,
    payload_store: "ResearchPayloadStore",
) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    compact = payload_store.compact_copy(value)
    encoded = json.dumps(
        compact, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
    ).encode("utf-8") + b"\n"
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    ResearchPayloadStore._fsync_directory(path.parent)


def read_json(
    path: str | Path,
    *,
    payload_store: "ResearchPayloadStore",
    hydrate: bool = True,
) -> Any:
    path = Path(path)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise PayloadStoreCorruptionError(f"Storage-aware JSON okunamadı: {path}: {error}") from error
    payload_store.validate_references(value)
    return payload_store.hydrate_copy(value) if hydrate else value


def write_jsonl_atomic(
    path: str | Path,
    rows,
    *,
    payload_store: "ResearchPayloadStore",
) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    compact_rows = [payload_store.compact_copy(row) for row in rows]
    encoded = b"".join(
        canonical_json_bytes(row) + b"\n" for row in compact_rows
    )
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    ResearchPayloadStore._fsync_directory(path.parent)


def read_jsonl(
    path: str | Path,
    *,
    payload_store: "ResearchPayloadStore",
    hydrate: bool = True,
) -> list[Any]:
    path = Path(path)
    rows = []
    try:
        with open_artifact_text(path) as handle:
            for line_number, raw in enumerate(handle, 1):
                if not raw.strip():
                    raise PayloadStoreCorruptionError(
                        f"{path.name}:{line_number} boş JSONL satırı."
                    )
                rows.append(json.loads(raw))
    except PayloadStoreCorruptionError:
        raise
    except (OSError, json.JSONDecodeError) as error:
        raise PayloadStoreCorruptionError(f"Storage-aware JSONL okunamadı: {path}: {error}") from error
    for row in rows:
        payload_store.validate_references(row)
    return [payload_store.hydrate_copy(row) for row in rows] if hydrate else rows


def validate_run_artifact_references(
    run_dir: str | Path,
    *,
    payload_store: "ResearchPayloadStore",
) -> int:
    """Fail closed if any durable JSON/JSONL reference cannot be resolved."""

    run_dir = Path(run_dir)
    checked = 0
    integrity_cache: set[tuple[Any, ...]] = set()
    for path in sorted(run_dir.rglob("*")):
        if not path.is_file() or STORE_DIRECTORY_NAME in path.parts:
            continue
        # During the Phase-0 seal transaction the verified .jsonl.zst target
        # intentionally coexists with its legacy source until manifest commit.
        # Validate the sealed representation once, matching resolver precedence,
        # instead of double-counting the same logical artifact.
        if path.suffix == ".jsonl" and path.with_name(path.name + ".zst").is_file():
            continue
        is_jsonl = path.suffix == ".jsonl" or path.name.endswith(".jsonl.zst")
        is_json = path.suffix == ".json"
        if not (is_json or is_jsonl) or path.name.endswith(".tmp"):
            continue
        try:
            if is_jsonl:
                with open_artifact_binary(path, resolve=False) as raw_handle:
                    import io
                    with io.TextIOWrapper(raw_handle, encoding="utf-8") as handle:
                        for line_number, line in enumerate(handle, 1):
                            if not line.strip():
                                continue
                            value = json.loads(line)
                            checked += payload_store.validate_references(
                                value, _integrity_cache=integrity_cache
                            )
            else:
                value = json.loads(path.read_text(encoding="utf-8"))
                checked += payload_store.validate_references(
                    value, _integrity_cache=integrity_cache
                )
        except (OSError, UnicodeError, json.JSONDecodeError, zstd.ZstdError) as error:
            raise PayloadStoreCorruptionError(
                f"Resume artifact JSON doğrulaması başarısız: {path}: {error}"
            ) from error
    return checked


def _iter_serialized_payload_refs(
    path: Path,
):
    """Yield known ref objects from JSON/JSONL without building the parent tree."""

    carry = b""
    consumed = 0
    seen_offsets: set[int] = set()
    with open_artifact_binary(path, resolve=False) as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            buffer = carry + chunk
            buffer_start = consumed - len(carry)
            for match in _SERIALIZED_REF_PATTERN.finditer(buffer):
                absolute_start = buffer_start + match.start("ref")
                if absolute_start in seen_offsets:
                    continue
                try:
                    ref = json.loads(match.group("ref"))
                except (UnicodeDecodeError, json.JSONDecodeError) as error:
                    raise PayloadStoreCorruptionError(
                        f"Serialized payload ref JSON bozuk: {path}: {error}"
                    ) from error
                if not is_payload_ref(ref):
                    raise PayloadStoreCorruptionError(
                        f"Serialized payload ref contract bozuk: {path}"
                    )
                seen_offsets.add(absolute_start)
                yield (
                    match.group("key").decode("ascii"),
                    ref,
                    len(match.group("ref")),
                )
            consumed += len(chunk)
            carry = buffer[-_SERIALIZED_REF_OVERLAP_BYTES:]


def build_storage_acceptance_report(
    run_dir: str | Path,
    *,
    payload_store: "ResearchPayloadStore",
    observed_point_count: int,
) -> dict[str, Any]:
    """Measure compact bytes against a streaming inline-size projection.

    The baseline starts with the exact durable artifact bytes outside the
    content-addressed store, then replaces each serialized payload reference
    with its verified canonical raw payload size.  No payload tree or full
    JSON artifact is hydrated, so the acceptance measurement remains bounded
    for long runs as well as for JSONL inputs.
    """

    if (
        isinstance(observed_point_count, bool)
        or not isinstance(observed_point_count, int)
        or observed_point_count <= 0
    ):
        raise ValueError("observed_point_count positive int olmalıdır.")
    root = Path(run_dir)
    compact_bytes = 0
    estimated_inline_bytes = 0
    durable_json_files = 0
    referenced_payload_count = 0
    verified_refs: dict[str, tuple[int, int]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name.endswith(".tmp") or path.name == ".store.lock":
            continue
        compact_bytes += path.stat().st_size
        if STORE_DIRECTORY_NAME in path.parts:
            continue
        is_jsonl = path.suffix == ".jsonl" or path.name.endswith(".jsonl.zst")
        is_json = path.suffix == ".json"
        if not (is_json or is_jsonl):
            estimated_inline_bytes += path.stat().st_size
            continue
        durable_json_files += 1
        if path.name.endswith(".jsonl.zst"):
            logical_size = 0
            with open_artifact_binary(path, resolve=False) as logical_handle:
                for chunk in iter(lambda: logical_handle.read(1024 * 1024), b""):
                    logical_size += len(chunk)
            estimated_inline_bytes += logical_size
        else:
            estimated_inline_bytes += path.stat().st_size
        try:
            for ref_key, ref, serialized_ref_bytes in (
                _iter_serialized_payload_refs(path)
            ):
                referenced_payload_count += 1
                identity = (int(ref["rawBytes"]), int(ref["compressedBytes"]))
                previous = verified_refs.get(ref["sha256"])
                if previous is None:
                    payload_store.validate_ref_integrity(ref)
                    verified_refs[ref["sha256"]] = identity
                elif previous != identity:
                    raise PayloadStoreCorruptionError(
                        f"Aynı SHA için ref metadata uyuşmuyor: {ref['sha256']}"
                    )
                inline_key = (
                    "data" if ref_key == "dataRef"
                    else "initialSnapshot"
                    if ref_key == "initialSnapshotCoreRef"
                    else "marketPanelRows"
                    if ref_key == "marketPanelChunkRef"
                    else _REF_TO_EXTERNALIZED_FIELD[ref_key][0]
                )
                compact_key_bytes = len(
                    json.dumps(ref_key, ensure_ascii=False).encode("utf-8")
                )
                inline_key_bytes = len(
                    json.dumps(inline_key, ensure_ascii=False).encode("utf-8")
                )
                estimated_inline_bytes += (
                    inline_key_bytes - compact_key_bytes
                    + int(ref["rawBytes"]) - serialized_ref_bytes
                )
        except (OSError, UnicodeError, json.JSONDecodeError, KeyError) as error:
            raise PayloadStoreCorruptionError(
                f"Storage acceptance artifact okunamadı: {path}: {error}"
            ) from error
    if estimated_inline_bytes <= 0:
        raise PayloadStoreContractError("Inline size baseline üretilemedi.")
    reduction = 1.0 - (compact_bytes / estimated_inline_bytes)
    projected_385 = int(round((compact_bytes / observed_point_count) * 385))
    return {
        "reportVersion": "1.1",
        "measurementMethod": "STREAMED_SERIALIZED_REF_EXPANSION_BASELINE",
        "observedPointCount": observed_point_count,
        "durableJsonArtifactCount": durable_json_files,
        "referencedPayloadOccurrenceCount": referenced_payload_count,
        "compactRunBytes": compact_bytes,
        "estimatedInlineRunBytes": estimated_inline_bytes,
        "reductionRatio": reduction,
        "reductionPercent": reduction * 100.0,
        "meetsMinimum85PercentReduction": reduction >= 0.85,
        "projected385PointBytes": projected_385,
        "projected385PointGiB": projected_385 / (1024 ** 3),
        "projected385Under1GiB": projected_385 < 1024 ** 3,
    }


class _ContentVerificationCache:
    """Bounded facts about verified bytes, never hydrated values or file metadata."""

    def __init__(self, max_entries: int = 32768) -> None:
        if max_entries < 0:
            raise ValueError("max_entries non-negative olmalıdır.")
        self.max_entries = max_entries
        self._entries: OrderedDict[tuple[Any, ...], None] = OrderedDict()
        self._lock = threading.RLock()

    def contains(self, key: tuple[Any, ...]) -> bool:
        with self._lock:
            if key not in self._entries:
                return False
            self._entries.move_to_end(key)
            return True

    def remember(self, key: tuple[Any, ...]) -> None:
        with self._lock:
            self._entries[key] = None
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class ResearchPayloadStore:
    """Durable content-addressed blob store with a bounded process-local LRU."""

    _thread_lock = threading.RLock()

    def __init__(
        self,
        run_dir: str | Path,
        *,
        create: bool = False,
        cache_bytes: int = DEFAULT_CACHE_BYTES,
        defer_manifest_materialization: bool | None = None,
    ) -> None:
        self.run_dir = Path(run_dir)
        self.root = self.run_dir / STORE_DIRECTORY_NAME
        self.blobs_root = self.root / "blobs"
        self.manifest_path = self.root / STORE_MANIFEST_FILENAME
        self.manifest_journal_path = self.root / STORE_MANIFEST_JOURNAL_FILENAME
        self.lock_path = self.root / ".store.lock"
        self.cache_bytes = int(cache_bytes)
        if self.cache_bytes < 0:
            raise ValueError("cache_bytes non-negative olmalıdır.")
        if create:
            self.blobs_root.mkdir(parents=True, exist_ok=True)
        elif not self.manifest_journal_path.exists():
            raise PayloadStoreContractError(
                "Storage schema 2.0 payload manifest journal eksik; Faz 1 run "
                "in-place okunamaz/resume edilemez. Yeni bir backtest başlatın: "
                f"{self.manifest_journal_path}"
            )
        self.defer_manifest_materialization = (
            bool(defer_manifest_materialization)
            if defer_manifest_materialization is not None
            else False
        )
        self._cache: OrderedDict[str, tuple[int, int, Any]] = OrderedDict()
        self._cache_size = 0
        self._manifest = self._load_or_initialize_manifest(create=create)
        self._pending_dedup_hits = 0
        self._pending_dedup_raw_bytes_saved = 0
        self.cleanup_temporary_files()

    def _load_or_initialize_manifest(self, *, create: bool) -> dict[str, Any]:
        if self.manifest_journal_path.exists():
            value, _, _ = self._replay_manifest_journal_locked()
            if self.manifest_path.exists():
                try:
                    materialized = json.loads(
                        self.manifest_path.read_text(encoding="utf-8")
                    )
                except (OSError, json.JSONDecodeError) as error:
                    raise PayloadStoreCorruptionError(
                        f"Payload store materialized manifest okunamadı: {error}"
                    ) from error
                validate_artifact_storage_contract(
                    materialized.get("storageContract")
                    if isinstance(materialized, Mapping) else None
                )
                if (
                    materialized.get("lastManifestJournalSequence")
                    == value.get("lastManifestJournalSequence")
                    and materialized.get("lastManifestJournalEntrySha256")
                    == value.get("lastManifestJournalEntrySha256")
                    and isinstance(materialized.get("sizeProjection"), Mapping)
                ):
                    value["sizeProjection"] = copy.deepcopy(
                        materialized["sizeProjection"]
                    )
            return value
        if self.manifest_path.exists():
            raise PayloadStoreContractError(
                "Faz 1 payload manifest bulundu fakat schema 2.0 manifest journal "
                "yok; runtime compatibility desteklenmiyor."
            )
        if not create:
            raise PayloadStoreContractError("Payload store manifest journal bulunamadı.")
        return self._empty_manifest()

    @staticmethod
    def _empty_manifest() -> dict[str, Any]:
        return {
            "manifestVersion": "2.0",
            "storageContract": artifact_storage_contract(),
            "uniqueBlobCount": 0,
            "dedupHitCount": 0,
            "dedupRawBytesSaved": 0,
            "rawBytesTotal": 0,
            "compressedBytesTotal": 0,
            "compressionRatio": None,
            "payloadKinds": {},
            "blobIndex": {},
            "lastManifestJournalSequence": 0,
            "lastManifestJournalEntrySha256": None,
        }

    def _load_materialized_manifest_for_audit(self) -> dict[str, Any] | None:
        if self.manifest_path.exists():
            try:
                value = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                raise PayloadStoreCorruptionError(
                    f"Payload store manifest okunamadı: {error}"
                ) from error
            if not isinstance(value, dict):
                raise PayloadStoreCorruptionError("Payload store manifest object olmalıdır.")
            identity = value.get("storageContract")
            validate_artifact_storage_contract(identity)
            if not isinstance(value.get("blobIndex"), dict):
                raise PayloadStoreCorruptionError("Payload store blobIndex object olmalıdır.")
            for item in value["blobIndex"].values():
                if "payloadKinds" not in item and isinstance(item.get("payloadKind"), str):
                    item["payloadKinds"] = [item.pop("payloadKind")]
            return value
        return None

    def _blob_path(self, sha256: str) -> Path:
        return self.blobs_root / sha256[:2] / f"{sha256}.json.zst"

    def _validate_ref(self, ref: Any) -> dict[str, Any]:
        if not is_payload_ref(ref):
            raise PayloadStoreContractError("Payload ref exact schema contract taşımıyor.")
        value = dict(ref)
        sha = value["sha256"]
        if not isinstance(sha, str) or len(sha) != 64 or any(
            char not in "0123456789abcdef" for char in sha
        ):
            raise PayloadStoreContractError("Payload ref sha256 geçersiz.")
        for field in ("rawBytes", "compressedBytes"):
            number = value[field]
            if isinstance(number, bool) or not isinstance(number, int) or number < 0:
                raise PayloadStoreContractError(f"Payload ref {field} geçersiz.")
        kind = value["payloadKind"]
        if not isinstance(kind, str) or not kind:
            raise PayloadStoreContractError("Payload ref payloadKind geçersiz.")
        return value

    def _locked(self):
        class _LockContext:
            def __init__(inner, outer):
                inner.outer = outer
                inner.handle = None

            def __enter__(inner):
                inner.outer.root.mkdir(parents=True, exist_ok=True)
                inner.handle = inner.outer.lock_path.open("a+b")
                fcntl.flock(inner.handle.fileno(), fcntl.LOCK_EX)
                return inner

            def __exit__(inner, exc_type, exc, tb):
                fcntl.flock(inner.handle.fileno(), fcntl.LOCK_UN)
                inner.handle.close()
        return _LockContext(self)

    def put(self, payload_kind: str, payload: Any) -> dict[str, Any]:
        if not isinstance(payload_kind, str) or not payload_kind:
            raise ValueError("payload_kind non-empty str olmalıdır.")
        raw = canonical_json_bytes(payload)
        sha = hashlib.sha256(raw).hexdigest()
        blob_path = self._blob_path(sha)
        with self._thread_lock, self._locked():
            indexed = self._manifest["blobIndex"].get(sha)
            if blob_path.exists():
                if indexed is None:
                    compressed_bytes = blob_path.stat().st_size
                    ref = {
                        "storageSchemaVersion": PAYLOAD_REF_SCHEMA_VERSION,
                        "payloadKind": payload_kind,
                        "sha256": sha,
                        "codec": STORAGE_CODEC,
                        "rawBytes": len(raw),
                        "compressedBytes": compressed_bytes,
                    }
                    self.validate_ref_integrity(ref)
                    self._register_unique(ref)
                else:
                    kinds = set(indexed.get("payloadKinds") or ())
                    kinds.add(payload_kind)
                    indexed["payloadKinds"] = sorted(kinds)
                    ref = {
                        "storageSchemaVersion": PAYLOAD_REF_SCHEMA_VERSION,
                        "payloadKind": payload_kind,
                        "sha256": sha,
                        "codec": STORAGE_CODEC,
                        "rawBytes": indexed["rawBytes"],
                        "compressedBytes": indexed["compressedBytes"],
                    }
                    self.validate_ref_integrity(ref)
                    self._manifest["dedupHitCount"] += 1
                    self._manifest["dedupRawBytesSaved"] = int(
                        self._manifest.get("dedupRawBytesSaved") or 0
                    ) + len(raw)
                    self._pending_dedup_hits += 1
                    self._pending_dedup_raw_bytes_saved += len(raw)
                return copy.deepcopy(ref)

            compressor = zstd.ZstdCompressor(
                level=STORAGE_CODEC_LEVEL,
                write_checksum=True,
                write_content_size=True,
            )
            compressed = compressor.compress(raw)
            blob_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = blob_path.with_name(
                f"{blob_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
            )
            with temporary.open("wb") as handle:
                handle.write(compressed)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, blob_path)
            self._fsync_directory(blob_path.parent)
            ref = {
                "storageSchemaVersion": PAYLOAD_REF_SCHEMA_VERSION,
                "payloadKind": payload_kind,
                "sha256": sha,
                "codec": STORAGE_CODEC,
                "rawBytes": len(raw),
                "compressedBytes": len(compressed),
            }
            self.validate_ref_integrity(ref)
            self._register_unique(ref)
            return copy.deepcopy(ref)

    def _register_unique(self, ref: Mapping[str, Any]) -> None:
        sha = str(ref["sha256"])
        self._manifest["blobIndex"][sha] = {
            "payloadKinds": [ref["payloadKind"]],
            "rawBytes": ref["rawBytes"],
            "compressedBytes": ref["compressedBytes"],
        }
        self._recompute_manifest_totals()

    def _recompute_manifest_totals(self) -> None:
        index = self._manifest["blobIndex"]
        kinds: dict[str, dict[str, int]] = {}
        for item in index.values():
            for payload_kind in item.get("payloadKinds") or ():
                bucket = kinds.setdefault(payload_kind, {
                    "uniqueBlobCount": 0, "rawBytes": 0, "compressedBytes": 0,
                })
                bucket["uniqueBlobCount"] += 1
                bucket["rawBytes"] += int(item["rawBytes"])
                bucket["compressedBytes"] += int(item["compressedBytes"])
        self._manifest["uniqueBlobCount"] = len(index)
        self._manifest["rawBytesTotal"] = sum(int(v["rawBytes"]) for v in index.values())
        self._manifest["compressedBytesTotal"] = sum(
            int(v["compressedBytes"]) for v in index.values()
        )
        raw_total = self._manifest["rawBytesTotal"]
        compressed_total = self._manifest["compressedBytesTotal"]
        self._manifest["compressionRatio"] = (
            compressed_total / raw_total if raw_total else None
        )
        for bucket in kinds.values():
            bucket["compressionRatio"] = (
                bucket["compressedBytes"] / bucket["rawBytes"]
                if bucket["rawBytes"] else None
            )
        self._manifest["payloadKinds"] = kinds

    def resolve(self, payload_ref: Mapping[str, Any]) -> Any:
        return self._decode_ref(payload_ref, use_cache=True)

    def clear_cache(self) -> None:
        """Release process-local hydrated values without changing durability."""
        self._cache.clear()
        self._cache_size = 0

    def validate_ref_integrity(self, payload_ref: Mapping[str, Any]) -> None:
        """Verify a blob without retaining its hydrated object in the LRU."""
        ref = self._validate_ref(payload_ref)
        self._validate_blob_bytes(ref, self._read_blob_bytes(ref))
        self._merge_verified_ref(ref)

    def _validate_ref_with_content_cache(
        self, payload_ref: Mapping[str, Any], cache: _ContentVerificationCache
    ) -> None:
        ref = self._validate_ref(payload_ref)
        # Always read the actual file, including on hits. A filename, stat tuple,
        # or a warm hydration cache cannot establish that its bytes are intact.
        compressed = self._read_blob_bytes(ref)
        key = (
            ref["storageSchemaVersion"], ref["codec"], ref["payloadKind"],
            ref["sha256"], ref["rawBytes"], ref["compressedBytes"],
            hashlib.sha256(compressed).digest(),
        )
        verified = cache.contains(key)
        if not verified:
            self._validate_blob_bytes(ref, compressed)
        # Cache hits must still repair pending inventory and check its sizes.
        self._merge_verified_ref(ref)
        if not verified:
            cache.remember(key)

    def _merge_verified_ref(self, ref: Mapping[str, Any]) -> None:
        # A crash may durably publish a ref immediately before the next
        # manifest checkpoint.  Treat the ref+verified blob as authoritative
        # and repair this instance's pending inventory; the next locked
        # checkpoint merges it with every other writer's durable inventory.
        with self._thread_lock:
            indexed = self._manifest["blobIndex"].get(ref["sha256"])
            if indexed is None:
                self._manifest["blobIndex"][ref["sha256"]] = {
                    "payloadKinds": [ref["payloadKind"]],
                    "rawBytes": ref["rawBytes"],
                    "compressedBytes": ref["compressedBytes"],
                }
            else:
                for field in ("rawBytes", "compressedBytes"):
                    if int(indexed[field]) != int(ref[field]):
                        raise PayloadStoreCorruptionError(
                            f"Manifest/ref {field} uyuşmuyor: {ref['sha256']}"
                        )
                indexed["payloadKinds"] = sorted({
                    *(indexed.get("payloadKinds") or ()), ref["payloadKind"],
                })

    def _decode_ref(self, payload_ref: Mapping[str, Any], *, use_cache: bool) -> Any:
        ref = self._validate_ref(payload_ref)
        sha = ref["sha256"]
        if use_cache:
            cached = self._cache.get(sha)
            if cached is not None:
                cached_raw_bytes, cached_compressed_bytes, cached_value = cached
                if ref["rawBytes"] != cached_raw_bytes:
                    raise PayloadStoreCorruptionError(
                        f"Cached blob rawBytes uyuşmuyor: {sha}"
                    )
                if ref["compressedBytes"] != cached_compressed_bytes:
                    raise PayloadStoreCorruptionError(
                        f"Cached blob compressedBytes uyuşmuyor: {sha}"
                    )
                self._cache.move_to_end(sha)
                return copy.deepcopy(cached_value)
        value = self._validate_blob_bytes(ref, self._read_blob_bytes(ref))
        if use_cache:
            self._cache_insert(
                sha, ref["rawBytes"], ref["compressedBytes"], value
            )
        return copy.deepcopy(value)

    def _read_blob_bytes(self, ref: Mapping[str, Any]) -> bytes:
        sha = ref["sha256"]
        path = self._blob_path(sha)
        if not path.exists():
            raise PayloadStoreCorruptionError(f"Referans verilen blob eksik: {sha}")
        try:
            compressed = path.read_bytes()
        except OSError as error:
            raise PayloadStoreCorruptionError(f"Blob okunamadı {sha}: {error}") from error
        if len(compressed) != ref["compressedBytes"]:
            raise PayloadStoreCorruptionError(f"Blob compressedBytes uyuşmuyor: {sha}")
        return compressed

    @staticmethod
    def _validate_blob_bytes(ref: Mapping[str, Any], compressed: bytes) -> Any:
        sha = ref["sha256"]
        try:
            raw = zstd.ZstdDecompressor().decompress(
                compressed, max_output_size=max(1, ref["rawBytes"])
            )
        except zstd.ZstdError as error:
            raise PayloadStoreCorruptionError(f"Zstandard blob açılamadı {sha}: {error}") from error
        if len(raw) != ref["rawBytes"]:
            raise PayloadStoreCorruptionError(f"Blob rawBytes uyuşmuyor: {sha}")
        if hashlib.sha256(raw).hexdigest() != sha:
            raise PayloadStoreCorruptionError(f"Blob canonical SHA uyuşmuyor: {sha}")
        try:
            value = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise PayloadStoreCorruptionError(f"Blob canonical JSON bozuk {sha}: {error}") from error
        if canonical_json_bytes(value) != raw:
            raise PayloadStoreCorruptionError(f"Blob canonical JSON byte contract bozuk: {sha}")
        return value

    def _cache_insert(
        self, sha: str, raw_size: int, compressed_size: int, value: Any
    ) -> None:
        if self.cache_bytes == 0 or raw_size > self.cache_bytes:
            return
        previous = self._cache.pop(sha, None)
        if previous is not None:
            self._cache_size -= previous[0]
        self._cache[sha] = (
            raw_size, compressed_size, copy.deepcopy(value)
        )
        self._cache.move_to_end(sha)
        self._cache_size += raw_size
        while self._cache_size > self.cache_bytes and self._cache:
            _, (evicted_size, _, _) = self._cache.popitem(last=False)
            self._cache_size -= evicted_size

    def compact_copy(self, value: Any) -> Any:
        if isinstance(value, Mapping):
            if is_payload_ref(value):
                return copy.deepcopy(dict(value))
            for field, (ref_key, _, _) in _EXTERNALIZED_FIELDS.items():
                if field in value and ref_key in value:
                    raise PayloadStoreContractError(
                        f"Inline {field} ve {ref_key} aynı kayıtta karışamaz."
                    )
            output: dict[str, Any] = {}
            for key, child in value.items():
                contract = _EXTERNALIZED_FIELDS.get(key)
                if contract is not None and isinstance(child, Mapping):
                    ref_key, payload_kind, minimum_bytes = contract
                    if _should_externalize(key, child, minimum_bytes):
                        output[ref_key] = self.put(payload_kind, child)
                        continue
                output[key] = self.compact_copy(child)
            return output
        if isinstance(value, list):
            return [self.compact_copy(item) for item in value]
        if isinstance(value, tuple):
            return [self.compact_copy(item) for item in value]
        return copy.deepcopy(value)

    def hydrate_copy(self, value: Any) -> Any:
        if isinstance(value, Mapping):
            for field, (ref_key, _, _) in _EXTERNALIZED_FIELDS.items():
                if field in value and ref_key in value:
                    raise PayloadStoreContractError(
                        f"Inline {field} ve {ref_key} aynı kayıtta karışamaz."
                    )
            output: dict[str, Any] = {}
            for key, child in value.items():
                externalized = _REF_TO_EXTERNALIZED_FIELD.get(key)
                if externalized is not None and is_payload_ref(
                    child, payload_kind=externalized[1]
                ):
                    output[externalized[0]] = self.resolve(child)
                elif key == "dataRef" and is_payload_ref(
                    child, payload_kind="postEntryMarketStructureData"
                ):
                    output["data"] = self.resolve(child)
                elif key == "marketPanelChunkRef" and is_payload_ref(
                    child, payload_kind="preEntryMarketPanelChunk"
                ):
                    output["marketPanelRows"] = self.resolve(child)
                else:
                    output[key] = self.hydrate_copy(child)
            return output
        if isinstance(value, list):
            return [self.hydrate_copy(item) for item in value]
        return copy.deepcopy(value)

    def rehome_copy(
        self, value: Any, destination: "ResearchPayloadStore"
    ) -> Any:
        """Copy a compact tree to another store one referenced blob at a time."""

        if not isinstance(destination, ResearchPayloadStore):
            raise TypeError("destination ResearchPayloadStore olmalıdır.")
        if is_payload_ref(value):
            ref = self._validate_ref(value)
            return destination.put(
                ref["payloadKind"], self._decode_ref(ref, use_cache=False)
            )
        if isinstance(value, Mapping):
            return {
                key: self.rehome_copy(child, destination)
                for key, child in value.items()
            }
        if isinstance(value, list):
            return [self.rehome_copy(child, destination) for child in value]
        if isinstance(value, tuple):
            return [self.rehome_copy(child, destination) for child in value]
        return copy.deepcopy(value)

    def compact_stage4_raw_record(self, record: Mapping[str, Any]) -> dict[str, Any]:
        value = copy.deepcopy(dict(record))
        if "data" in value and "dataRef" in value:
            raise PayloadStoreContractError("Stage-4 data ve dataRef birlikte taşınamaz.")
        if "dataRef" in value:
            if not is_payload_ref(
                value["dataRef"], payload_kind="postEntryMarketStructureData"
            ):
                raise PayloadStoreContractError("Stage-4 dataRef contract bozuk.")
            return value
        data = value.pop("data", None)
        if data is None:
            raise PayloadStoreContractError("Stage-4 raw row data alanı eksik.")
        value["dataRef"] = self.put("postEntryMarketStructureData", data)
        return value

    def hydrate_stage4_raw_record(self, record: Mapping[str, Any]) -> dict[str, Any]:
        value = copy.deepcopy(dict(record))
        if "data" in value:
            raise PayloadStoreContractError(
                "Referanslı Stage-4 indeksi inline data içeremez."
            )
        ref = value.pop("dataRef", None)
        if ref is None:
            raise PayloadStoreContractError("Referanslı Stage-4 indeksi dataRef içermiyor.")
        if not is_payload_ref(ref, payload_kind="postEntryMarketStructureData"):
            raise PayloadStoreContractError("Stage-4 dataRef contract bozuk.")
        value["data"] = self.resolve(ref)
        return value

    def validate_references(
        self, value: Any, *, _integrity_cache: set[tuple[Any, ...]] | None = None,
        _content_verification_cache: _ContentVerificationCache | None = None,
    ) -> int:
        """Validate compact reference shape and blob integrity.

        ``_integrity_cache`` is an internal run-scan optimization: every
        occurrence is still schema-checked and counted, while identical refs
        need not decompress the same immutable content-addressed blob hundreds
        of times during a run-wide integrity scan.  Normal callers keep the
        historical behavior because the cache defaults to ``None``.

        Timeline appends may instead supply ``_content_verification_cache``.
        This cache requires a fresh file read and compressed-content hash for
        every occurrence, including hits. Public replay never opts into it.
        """
        if _integrity_cache is not None and _content_verification_cache is not None:
            raise ValueError("Integrity cache modes cannot be combined.")
        count = 0
        if isinstance(value, Mapping):
            for field, (ref_key, _, minimum_bytes) in _EXTERNALIZED_FIELDS.items():
                child = value.get(field)
                if isinstance(child, Mapping) and _should_externalize(
                    field, child, minimum_bytes
                ):
                    raise PayloadStoreContractError(
                        f"Referanslı run artifact'i inline ağır {field} içeriyor."
                    )
                if field in value and ref_key in value:
                    raise PayloadStoreContractError(
                        f"Inline {field} ve {ref_key} birlikte taşınamaz."
                    )
            if "marketStructureRef" in value and isinstance(value.get("data"), Mapping):
                raise PayloadStoreContractError(
                    "Referanslı Stage-4 raw index inline data içeriyor."
                )
            for key, child in value.items():
                if key in {
                    *_REF_TO_EXTERNALIZED_FIELD,
                    "dataRef",
                    "initialSnapshotCoreRef",
                    "marketPanelChunkRef",
                }:
                    # Integrity scans must not populate the hydration LRU.
                    # A run-wide scan may, however, reuse a tiny identity-only
                    # cache so repeated occurrences of the same immutable blob
                    # are not decompressed repeatedly.  Every occurrence still
                    # runs the exact ref-schema contract above.
                    ref = self._validate_ref(child)
                    cache_key = (
                        ref["sha256"], ref["payloadKind"],
                        ref["rawBytes"], ref["compressedBytes"],
                    )
                    if _content_verification_cache is not None:
                        self._validate_ref_with_content_cache(
                            ref, _content_verification_cache
                        )
                    elif _integrity_cache is None or cache_key not in _integrity_cache:
                        self.validate_ref_integrity(ref)
                        if _integrity_cache is not None:
                            _integrity_cache.add(cache_key)
                    count += 1
                else:
                    count += self.validate_references(
                        child, _integrity_cache=_integrity_cache,
                        _content_verification_cache=_content_verification_cache,
                    )
        elif isinstance(value, list):
            for child in value:
                count += self.validate_references(
                    child, _integrity_cache=_integrity_cache,
                    _content_verification_cache=_content_verification_cache,
                )
        return count

    def validate_compact_shape(self, value: Any) -> int:
        """Validate ref schemas/mixed-form rules without reading blob bodies."""

        count = 0
        if isinstance(value, Mapping):
            for field, (ref_key, _, minimum_bytes) in _EXTERNALIZED_FIELDS.items():
                child = value.get(field)
                if isinstance(child, Mapping) and _should_externalize(
                    field, child, minimum_bytes
                ):
                    raise PayloadStoreContractError(
                        f"Referanslı run artifact'i inline ağır {field} içeriyor."
                    )
                if field in value and ref_key in value:
                    raise PayloadStoreContractError(
                        f"Inline {field} ve {ref_key} birlikte taşınamaz."
                    )
            if "marketStructureRef" in value and isinstance(value.get("data"), Mapping):
                raise PayloadStoreContractError(
                    "Referanslı Stage-4 raw index inline data içeriyor."
                )
            for key, child in value.items():
                if key in {
                    *_REF_TO_EXTERNALIZED_FIELD,
                    "dataRef",
                    "initialSnapshotCoreRef",
                    "marketPanelChunkRef",
                }:
                    self._validate_ref(child)
                    count += 1
                else:
                    count += self.validate_compact_shape(child)
        elif isinstance(value, list):
            for child in value:
                count += self.validate_compact_shape(child)
        return count

    @staticmethod
    def _manifest_entry_hash(value: Mapping[str, Any]) -> str:
        return hashlib.sha256(canonical_json_bytes(value)).hexdigest()

    @staticmethod
    def _apply_manifest_delta(manifest: dict[str, Any], delta: Mapping[str, Any]) -> None:
        blob_delta = delta["blobIndex"]
        if not isinstance(blob_delta, Mapping):
            raise PayloadStoreCorruptionError("Manifest journal blobIndex delta bozuk.")
        for sha, item in blob_delta.items():
            if not isinstance(item, Mapping):
                raise PayloadStoreCorruptionError("Manifest journal blob item bozuk.")
            existing = manifest["blobIndex"].get(sha)
            normalized = {
                "payloadKinds": sorted(set(item.get("payloadKinds") or ())),
                "rawBytes": int(item["rawBytes"]),
                "compressedBytes": int(item["compressedBytes"]),
            }
            if existing is None:
                manifest["blobIndex"][sha] = normalized
            else:
                for size_field in ("rawBytes", "compressedBytes"):
                    if int(existing[size_field]) != normalized[size_field]:
                        raise PayloadStoreCorruptionError(
                            f"Manifest journal {size_field} uyuşmuyor: {sha}"
                        )
                existing["payloadKinds"] = sorted({
                    *(existing.get("payloadKinds") or ()),
                    *normalized["payloadKinds"],
                })
        for counter in ("dedupHitCount", "dedupRawBytesSaved"):
            increment = delta[counter]
            if isinstance(increment, bool) or not isinstance(increment, int) or increment < 0:
                raise PayloadStoreCorruptionError(
                    f"Manifest journal {counter} delta geçersiz."
                )
            manifest[counter] += increment

    def _replay_manifest_journal_locked(
        self,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
        manifest = self._empty_manifest()
        entries: list[dict[str, Any]] = []
        previous_sha = None
        if not self.manifest_journal_path.exists():
            return manifest, entries, previous_sha
        try:
            raw = self.manifest_journal_path.read_bytes()
        except OSError as error:
            raise PayloadStoreCorruptionError(
                f"Manifest journal okunamadı: {error}"
            ) from error
        if raw and not raw.endswith(b"\n"):
            last_newline = raw.rfind(b"\n")
            prefix_end = last_newline + 1
            tail = raw[prefix_end:]
            recovery_root = self.run_dir / ".recovery"
            recovery_root.mkdir(parents=True, exist_ok=True)
            recovery_path = recovery_root / (
                f"manifest_journal_tail_{len(raw):020d}.bin"
            )
            if recovery_path.exists():
                if recovery_path.read_bytes() != tail:
                    raise PayloadStoreCorruptionError(
                        "Manifest journal recovery hedefi çakışıyor."
                    )
            else:
                with recovery_path.open("xb") as handle:
                    handle.write(tail)
                    handle.flush()
                    os.fsync(handle.fileno())
            with self.manifest_journal_path.open("r+b") as handle:
                handle.truncate(prefix_end)
                handle.flush()
                os.fsync(handle.fileno())
            self._fsync_directory(self.root)
            self._fsync_directory(recovery_root)
            raw = raw[:prefix_end]
        for line_number, line in enumerate(raw.splitlines(), 1):
            if not line:
                raise PayloadStoreCorruptionError(
                    f"Manifest journal iç boş satır: {line_number}"
                )
            try:
                entry = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise PayloadStoreCorruptionError(
                    f"Manifest journal satırı bozuk: {line_number}: {error}"
                ) from error
            required = {
                "manifestJournalSchemaVersion", "sequence", "delta",
                "checkpoint", "previousEntrySha256", "entrySha256",
            }
            if not isinstance(entry, Mapping) or set(entry) != required:
                raise PayloadStoreCorruptionError("Manifest journal envelope schema bozuk.")
            entry = dict(entry)
            if entry["manifestJournalSchemaVersion"] != STORE_MANIFEST_JOURNAL_SCHEMA_VERSION:
                raise PayloadStoreCorruptionError("Manifest journal schema uyuşmuyor.")
            if entry["sequence"] != line_number:
                raise PayloadStoreCorruptionError("Manifest journal sequence boşluğu.")
            if entry["previousEntrySha256"] != previous_sha:
                raise PayloadStoreCorruptionError("Manifest journal hash-chain koptu.")
            base = {key: entry[key] for key in entry if key != "entrySha256"}
            if self._manifest_entry_hash(base) != entry["entrySha256"]:
                raise PayloadStoreCorruptionError("Manifest journal entry SHA uyuşmuyor.")
            delta = entry["delta"]
            if not isinstance(delta, Mapping) or set(delta) != {
                "blobIndex", "dedupHitCount", "dedupRawBytesSaved",
            }:
                raise PayloadStoreCorruptionError("Manifest journal delta schema bozuk.")
            checkpoint = entry["checkpoint"]
            if checkpoint is not None:
                if not isinstance(checkpoint, Mapping) or set(checkpoint) != {
                    "timelineEntrySha256"
                }:
                    raise PayloadStoreCorruptionError(
                        "Manifest journal checkpoint bağlantısı bozuk."
                    )
                timeline_sha = checkpoint["timelineEntrySha256"]
                if (
                    not isinstance(timeline_sha, str)
                    or len(timeline_sha) != 64
                    or any(character not in "0123456789abcdef" for character in timeline_sha)
                ):
                    raise PayloadStoreCorruptionError(
                        "Manifest journal timelineEntrySha256 geçersiz."
                    )
            self._apply_manifest_delta(manifest, delta)
            entries.append(entry)
            previous_sha = entry["entrySha256"]
        manifest["lastManifestJournalSequence"] = len(entries)
        manifest["lastManifestJournalEntrySha256"] = previous_sha
        self._manifest = manifest
        self._recompute_manifest_totals()
        return self._manifest, entries, previous_sha

    def checkpoint_manifest(
        self,
        *,
        observed_point_count: int | None = None,
        materialize: bool | None = None,
        timeline_entry_sha256: str | None = None,
    ) -> dict[str, Any]:
        if observed_point_count is not None:
            if (
                isinstance(observed_point_count, bool)
                or not isinstance(observed_point_count, int)
                or observed_point_count < 0
            ):
                raise ValueError("observed_point_count non-negative int olmalıdır.")
        if materialize is None:
            materialize = not self.defer_manifest_materialization
        if timeline_entry_sha256 is not None and (
            not isinstance(timeline_entry_sha256, str)
            or len(timeline_entry_sha256) != 64
            or any(
                character not in "0123456789abcdef"
                for character in timeline_entry_sha256
            )
        ):
            raise ValueError("timeline_entry_sha256 lowercase SHA-256 olmalıdır.")
        with self._thread_lock, self._locked():
            # Replay builds a new inventory. Retain the pending index under the
            # writer lock so its entries can be merged without cloning it.
            local_index = self._manifest.get("blobIndex") or {}
            durable, entries, previous_sha = self._replay_manifest_journal_locked()
            blob_delta: dict[str, Any] = {}
            for sha, local in local_index.items():
                existing = durable["blobIndex"].get(sha)
                if existing is None:
                    blob_delta[sha] = copy.deepcopy(local)
                    continue
                for size_field in ("rawBytes", "compressedBytes"):
                    if int(existing[size_field]) != int(local[size_field]):
                        raise PayloadStoreCorruptionError(
                            f"Manifest delta {size_field} uyuşmuyor: {sha}"
                        )
                if set(local.get("payloadKinds") or ()) - set(
                    existing.get("payloadKinds") or ()
                ):
                    blob_delta[sha] = copy.deepcopy(local)
            delta = {
                "blobIndex": blob_delta,
                "dedupHitCount": self._pending_dedup_hits,
                "dedupRawBytesSaved": self._pending_dedup_raw_bytes_saved,
            }
            base = {
                "manifestJournalSchemaVersion": STORE_MANIFEST_JOURNAL_SCHEMA_VERSION,
                "sequence": len(entries) + 1,
                "delta": delta,
                "checkpoint": (
                    {"timelineEntrySha256": timeline_entry_sha256}
                    if timeline_entry_sha256 is not None
                    else None
                ),
                "previousEntrySha256": previous_sha,
            }
            entry = {**base, "entrySha256": self._manifest_entry_hash(base)}
            self.root.mkdir(parents=True, exist_ok=True)
            with self.manifest_journal_path.open("ab") as handle:
                handle.write(canonical_json_bytes(entry) + b"\n")
                handle.flush()
                os.fsync(handle.fileno())
            self._fsync_directory(self.root)
            # The existing journal was verified under the same writer lock.
            # Apply our durable append using the replay projection directly.
            self._apply_manifest_delta(durable, delta)
            durable["lastManifestJournalSequence"] = entry["sequence"]
            durable["lastManifestJournalEntrySha256"] = entry["entrySha256"]
            self._manifest = durable
            self._recompute_manifest_totals()
            self._pending_dedup_hits = 0
            self._pending_dedup_raw_bytes_saved = 0
            if materialize:
                self._materialize_manifest_locked(observed_point_count)
            return copy.deepcopy(entry)

    def materialize_manifest(
        self, *, observed_point_count: int | None = None
    ) -> dict[str, Any]:
        with self._thread_lock, self._locked():
            self._manifest, _, _ = self._replay_manifest_journal_locked()
            self._materialize_manifest_locked(observed_point_count)
            return copy.deepcopy(self._manifest)

    def _materialize_manifest_locked(self, observed_point_count: int | None) -> None:
        if observed_point_count:
            total_bytes = sum(
                path.stat().st_size
                for path in self.run_dir.rglob("*")
                if (
                    path.is_file()
                    and not path.name.endswith(".tmp")
                    and path != self.manifest_path
                    and path != self.lock_path
                )
            )
            bytes_per_point = total_bytes / observed_point_count
            projection = int(round(bytes_per_point * 385))
            self._manifest["sizeProjection"] = {
                "observedPointCount": observed_point_count,
                "observedRunBytes": total_bytes,
                "bytesPerObservedPoint": bytes_per_point,
                "projected385PointBytes": projection,
                "projected385PointGiB": projection / (1024 ** 3),
                "projected385Under1GiB": projection < 1024 ** 3,
            }
        self._recompute_manifest_totals()
        temporary = self.manifest_path.with_name(self.manifest_path.name + ".tmp")
        encoded = json.dumps(
            self._manifest, ensure_ascii=False, sort_keys=True, indent=2,
            allow_nan=False,
        ).encode("utf-8") + b"\n"
        with temporary.open("wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.manifest_path)
        self._fsync_directory(self.root)

    def cleanup_temporary_files(self) -> int:
        if not self.root.exists():
            return 0
        removed = 0
        for path in self.root.rglob("*.tmp"):
            if path.is_file():
                path.unlink()
                removed += 1
        return removed

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    @property
    def manifest(self) -> dict[str, Any]:
        self._recompute_manifest_totals()
        return copy.deepcopy(self._manifest)
