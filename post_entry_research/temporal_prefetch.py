"""Fail-closed temporal prefetch support for Stage-4 funding and spot data."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import threading
from pathlib import Path
from typing import Callable, Mapping
from .durability import fsync_parent_directory


POST_ENTRY_CACHE_VERSION = "1.1"
POST_ENTRY_CACHE_MODES = ("off", "shadow", "safe")
POST_ENTRY_CACHE_DEFAULT_MODE = "safe"
FUNDING_LOOKBACK_MS = 7 * 86_400_000
SPOT_INTERVAL_MS = 15 * 60_000
SPOT_ENDPOINT_LIMIT = 30
MANIFEST_FILENAME = "post_entry_temporal_cache_manifest.json"
FUNDING_FILENAME = "post_entry_funding_prefetch.jsonl"
SPOT_FILENAME = "post_entry_spot_prefetch.jsonl"
PARITY_FILENAME = "post_entry_prefetch_parity.json"
MAX_MISMATCH_SAMPLES = 20
ROW_INTEGRITY_FIELD = "rowIntegritySha256"
ATTESTATION_SCHEMA_VERSION = "1.1"


def _canonical_json(value) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def _sha256(value) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _row_integrity_hash(row: Mapping) -> str:
    payload = dict(row)
    payload.pop(ROW_INTEGRITY_FIELD, None)
    return _sha256(payload)


def _seal_row(row: Mapping) -> dict:
    sealed = copy.deepcopy(dict(row))
    sealed[ROW_INTEGRITY_FIELD] = _row_integrity_hash(sealed)
    return sealed


POST_ENTRY_CACHE_POLICY = {
    "version": POST_ENTRY_CACHE_VERSION,
    "fundingLookbackMs": FUNDING_LOOKBACK_MS,
    "fundingSelection": "LATEST_FUNDING_TIME_LTE_CUTOFF",
    "spotIntervalMs": SPOT_INTERVAL_MS,
    "spotEndpointLimit": SPOT_ENDPOINT_LIMIT,
    "spotSelection": "LAST_30_OPEN_TIME_LTE_CUTOFF_THEN_CLOSE_TIME_LT_CUTOFF",
    "gapPolicy": "POINT_FALLBACK",
    "fillPolicy": "FORBIDDEN",
    "rowIntegrity": "SHA256_CANONICAL_ROW_V1",
}
POST_ENTRY_CACHE_POLICY_HASH = _sha256(POST_ENTRY_CACHE_POLICY)


def normalize_post_entry_cache_mode(value: str | None) -> str:
    normalized = POST_ENTRY_CACHE_DEFAULT_MODE if value is None else str(value).strip().lower()
    if normalized not in POST_ENTRY_CACHE_MODES:
        raise ValueError(
            "post-entry cache mode off, shadow veya safe olmalıdır."
        )
    return normalized


def _atomic_write_json(path: Path, payload: Mapping) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    encoded = json.dumps(
        dict(payload), ensure_ascii=False, sort_keys=True,
        indent=2, allow_nan=False,
    ).encode("utf-8") + b"\n"
    with temporary.open("wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    fsync_parent_directory(path)


class TemporalPrefetchArtifactError(RuntimeError):
    pass


class TemporalPrefetchLegacyMigrationRequired(TemporalPrefetchArtifactError):
    pass


def _raise_if_legacy_safe_attestation(payload) -> None:
    if isinstance(payload, Mapping) and payload.get("schemaVersion") == "1.0":
        raise TemporalPrefetchLegacyMigrationRequired(
            "Legacy safe cache attestation schema 1.0 runtime workload'a bağlı "
            "değildir; in-place resume güvenli değil. Stage-4'ü yeni bir run "
            "klasöründe shadow modda yeniden üretip schema 1.1 attestation oluşturun."
        )


class _SymbolJsonlStore:
    def __init__(self, path: Path, *, validator: Callable[[Mapping], None]) -> None:
        self.path = path
        self.validator = validator
        self._rows: dict[str, dict] = {}
        self._canonical: dict[str, str] = {}
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            for line_number, raw in enumerate(
                self.path.read_text(encoding="utf-8").splitlines(), 1
            ):
                if not raw.strip():
                    raise TemporalPrefetchArtifactError(
                        f"{self.path.name}:{line_number} boş satır içeriyor."
                    )
                row = json.loads(raw)
                symbol = row.get("symbol") if isinstance(row, dict) else None
                if not isinstance(symbol, str) or not symbol:
                    raise TemporalPrefetchArtifactError(
                        f"{self.path.name}:{line_number} symbol geçersiz."
                    )
                self.validator(row)
                canonical = _canonical_json(row)
                if symbol in self._canonical:
                    raise TemporalPrefetchArtifactError(
                        f"{self.path.name}:{line_number} duplicate symbol: {symbol}"
                    )
                self._canonical[symbol] = canonical
                self._rows[symbol] = copy.deepcopy(row)
        except TemporalPrefetchArtifactError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as error:
            raise TemporalPrefetchArtifactError(
                f"{self.path.name} okunamadı: {error}"
            ) from error

    def get(self, symbol: str) -> dict | None:
        with self._lock:
            row = self._rows.get(symbol)
            return None if row is None else copy.deepcopy(row)

    def append(self, row: Mapping) -> None:
        if not isinstance(row, Mapping):
            raise TypeError("prefetch row mapping olmalıdır.")
        row = _seal_row(row)
        self.validator(row)
        symbol = row.get("symbol")
        if not isinstance(symbol, str) or not symbol:
            raise ValueError("prefetch row symbol non-empty str olmalıdır.")
        canonical = _canonical_json(dict(row))
        with self._lock:
            previous = self._canonical.get(symbol)
            if previous is not None:
                if previous != canonical:
                    raise TemporalPrefetchArtifactError(
                        f"{symbol} prefetch artifact farklı payload ile tekrar üretildi."
                    )
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("ab") as handle:
                handle.write((canonical + "\n").encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            self._canonical[symbol] = canonical
            self._rows[symbol] = copy.deepcopy(dict(row))


def _strictly_increasing_unique(values: list[int]) -> bool:
    return all(current > previous for previous, current in zip(values, values[1:]))


def _validate_funding_records(records) -> tuple[bool, str | None]:
    if not isinstance(records, list):
        return False, "FUNDING_ROOT_NOT_LIST"
    try:
        times = [int(item["fundingTime"]) for item in records]
        for item in records:
            if not math.isfinite(float(item["fundingRate"])):
                return False, "FUNDING_RATE_NOT_FINITE"
    except (KeyError, TypeError, ValueError):
        return False, "FUNDING_RECORD_INVALID"
    if not _strictly_increasing_unique(times):
        return False, "FUNDING_TIME_NOT_STRICTLY_INCREASING"
    return True, None


def _validate_spot_records(records) -> tuple[bool, str | None]:
    if not isinstance(records, list):
        return False, "SPOT_ROOT_NOT_LIST"
    try:
        opens = [int(item[0]) for item in records]
        for item in records:
            if len(item) < 8 or int(item[6]) != int(item[0]) + SPOT_INTERVAL_MS - 1:
                return False, "SPOT_CANDLE_DURATION_INVALID"
            if not math.isfinite(float(item[7])) or float(item[7]) < 0:
                return False, "SPOT_QUOTE_VOLUME_INVALID"
    except (IndexError, TypeError, ValueError):
        return False, "SPOT_RECORD_INVALID"
    if not _strictly_increasing_unique(opens):
        return False, "SPOT_OPEN_TIME_NOT_STRICTLY_INCREASING"
    return True, None


def _validate_common_cache_row(row: Mapping, *, expected_keys: set[str]) -> None:
    if not isinstance(row, Mapping) or set(row) != expected_keys:
        raise TemporalPrefetchArtifactError("Prefetch row key contract bozuk.")
    symbol = row.get("symbol")
    if not isinstance(symbol, str) or not symbol:
        raise TemporalPrefetchArtifactError("Prefetch row symbol geçersiz.")
    for key in ("requestedStartTimeMs", "requestedEndTimeMs"):
        value = row.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise TemporalPrefetchArtifactError(f"Prefetch row {key} geçersiz.")
    if row["requestedStartTimeMs"] > row["requestedEndTimeMs"]:
        raise TemporalPrefetchArtifactError("Prefetch row zaman aralığı geçersiz.")
    if not isinstance(row.get("complete"), bool) or not isinstance(row.get("trusted"), bool):
        raise TemporalPrefetchArtifactError("Prefetch complete/trusted bool olmalıdır.")
    if row.get("reason") is not None and (
        not isinstance(row["reason"], str) or not row["reason"]
    ):
        raise TemporalPrefetchArtifactError("Prefetch reason geçersiz.")
    if row.get("cacheVersion") != POST_ENTRY_CACHE_VERSION:
        raise TemporalPrefetchArtifactError("Prefetch cacheVersion uyuşmuyor.")
    if row.get("policyHash") != POST_ENTRY_CACHE_POLICY_HASH:
        raise TemporalPrefetchArtifactError("Prefetch policyHash uyuşmuyor.")
    integrity = row.get(ROW_INTEGRITY_FIELD)
    if not isinstance(integrity, str) or integrity != _row_integrity_hash(row):
        raise TemporalPrefetchArtifactError("Prefetch row integrity hash uyuşmuyor.")


def _validate_funding_cache_row(row: Mapping) -> None:
    keys = {
        "symbol", "requestedStartTimeMs", "requestedEndTimeMs", "complete",
        "trusted", "reason", "records", "cacheVersion", "policyHash",
        ROW_INTEGRITY_FIELD,
    }
    _validate_common_cache_row(row, expected_keys=keys)
    valid, reason = _validate_funding_records(row["records"])
    if not valid:
        raise TemporalPrefetchArtifactError(f"Funding prefetch records geçersiz: {reason}")
    start, end = row["requestedStartTimeMs"], row["requestedEndTimeMs"]
    for item in row["records"]:
        timestamp = int(item["fundingTime"])
        if not start <= timestamp <= end or item.get("symbol", row["symbol"]) != row["symbol"]:
            raise TemporalPrefetchArtifactError("Funding prefetch symbol/zaman kapsamı bozuk.")
    if row["trusted"] and not row["complete"]:
        raise TemporalPrefetchArtifactError("Trusted funding prefetch complete olmalıdır.")


def _validate_spot_cache_row(row: Mapping) -> None:
    keys = {
        "symbol", "spotSymbol", "requestedStartTimeMs", "requestedEndTimeMs",
        "complete", "trusted", "reason", "records", "cacheVersion",
        "policyHash", ROW_INTEGRITY_FIELD,
    }
    _validate_common_cache_row(row, expected_keys=keys)
    if not isinstance(row.get("spotSymbol"), str) or not row["spotSymbol"]:
        raise TemporalPrefetchArtifactError("Spot prefetch spotSymbol geçersiz.")
    if row.get("reason") == "NO_SPOT_PAIR":
        if not row["complete"] or not row["trusted"] or row["records"] != []:
            raise TemporalPrefetchArtifactError("NO_SPOT_PAIR prefetch contract bozuk.")
        return
    valid, reason = _validate_spot_records(row["records"])
    if not valid:
        raise TemporalPrefetchArtifactError(f"Spot prefetch records geçersiz: {reason}")
    start, end = row["requestedStartTimeMs"], row["requestedEndTimeMs"]
    if any(not start <= int(item[0]) <= end for item in row["records"]):
        raise TemporalPrefetchArtifactError("Spot prefetch zaman kapsamı bozuk.")
    if row["trusted"] and not row["complete"]:
        raise TemporalPrefetchArtifactError("Trusted spot prefetch complete olmalıdır.")


def _validate_attestation_payload(payload) -> tuple[dict, str]:
    _raise_if_legacy_safe_attestation(payload)
    if not isinstance(payload, dict):
        raise ValueError("Post-entry cache attestation root dict olmalıdır.")
    if payload.get("overallStatus") != "PASSED":
        raise ValueError("Post-entry cache attestation PASSED değildir.")
    if payload.get("cacheVersion") != POST_ENTRY_CACHE_VERSION:
        raise ValueError("Post-entry cache attestation sürümü güncel değil.")
    if payload.get("policyHash") != POST_ENTRY_CACHE_POLICY_HASH:
        raise ValueError("Post-entry cache attestation politika hash'i uyuşmuyor.")
    expected_top_keys = {
        "schemaVersion", "cacheVersion", "policyHash", "mode",
        "overallStatus", "expectedComparisonCount", "parityStateLost",
        "families", "workload",
    }
    if (
        set(payload) != expected_top_keys
        or payload.get("schemaVersion") != ATTESTATION_SCHEMA_VERSION
    ):
        raise ValueError("Post-entry cache attestation schema contract bozuk.")
    if payload.get("mode") != "shadow" or payload.get("parityStateLost") is not False:
        raise ValueError("Post-entry cache attestation shadow parity kanıtı değil.")
    expected_count = payload.get("expectedComparisonCount")
    if (
        isinstance(expected_count, bool) or not isinstance(expected_count, int)
        or expected_count <= 0
    ):
        raise ValueError("Post-entry cache attestation comparison count geçersiz.")
    workload = payload.get("workload")
    if not isinstance(workload, dict) or set(workload) != {
        "comparisonKeys", "spotResolutionBySymbol",
    }:
        raise ValueError("Post-entry cache attestation workload contract bozuk.")
    comparison_keys = workload.get("comparisonKeys")
    if (
        not isinstance(comparison_keys, list)
        or comparison_keys != sorted(set(comparison_keys))
        or len(comparison_keys) != expected_count
        or any(not isinstance(key, str) or "@" not in key for key in comparison_keys)
    ):
        raise ValueError("Post-entry cache attestation comparisonKeys geçersiz.")
    comparison_key_set = set(comparison_keys)
    symbols = {key.rsplit("@", 1)[0] for key in comparison_keys}
    spot_resolution = workload.get("spotResolutionBySymbol")
    if not isinstance(spot_resolution, dict) or set(spot_resolution) != symbols:
        raise ValueError("Post-entry cache attestation spot resolution kapsamı bozuk.")
    for symbol, resolution in spot_resolution.items():
        if (
            not isinstance(symbol, str) or not symbol
            or not isinstance(resolution, dict)
            or set(resolution) != {"spotSymbol", "available"}
            or not isinstance(resolution.get("spotSymbol"), str)
            or not resolution["spotSymbol"]
            or type(resolution.get("available")) is not bool
        ):
            raise ValueError("Post-entry cache attestation spot resolution geçersiz.")
    families = payload.get("families")
    if not isinstance(families, dict) or set(families) != {"funding", "spot"}:
        raise ValueError("Post-entry cache attestation families contract bozuk.")
    expected_family_keys = {
        "keyStatuses", "fallbackCount", "mismatchSamples", "matchCount",
        "mismatchCount", "unverifiedCount", "comparisonCount", "status",
    }
    for family in ("funding", "spot"):
        stats = families[family]
        if not isinstance(stats, dict) or set(stats) != expected_family_keys:
            raise ValueError(f"Post-entry cache attestation {family} contract bozuk.")
        statuses = stats.get("keyStatuses")
        if (
            stats.get("status") != "PASSED"
            or not isinstance(statuses, dict)
            or set(statuses) != comparison_key_set
            or any(not isinstance(key, str) or status != "MATCH" for key, status in statuses.items())
            or stats.get("matchCount") != expected_count
            or stats.get("comparisonCount") != expected_count
            or stats.get("mismatchCount") != 0
            or stats.get("unverifiedCount") != 0
            or stats.get("fallbackCount") != 0
            or stats.get("mismatchSamples") != []
        ):
            raise ValueError(f"Post-entry cache attestation {family} PASSED kanıtı tutarsız.")
    return copy.deepcopy(payload), _sha256(payload)


def _load_attestation(path: str | Path | None) -> tuple[dict, str]:
    if path is None:
        raise ValueError(
            "safe post-entry cache modu PASSED attestation gerektirir: "
            "--post-entry-cache-attestation <parity.json>. "
            "Kanıt üretmek için --post-entry-cache-mode shadow kullanın."
        )
    source = Path(path).expanduser().resolve()
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Post-entry cache attestation okunamadı: {error}") from error
    return _validate_attestation_payload(payload)


def _initialize_cache_manifest(run_dir, mode, attestation_payload, attestation_hash):
    """Freeze the selection before scanning, also for pre-Stage-4 resumes."""
    path = Path(run_dir) / MANIFEST_FILENAME
    expected = {
        "schemaVersion": "1.0",
        "cacheVersion": POST_ENTRY_CACHE_VERSION,
        "policyHash": POST_ENTRY_CACHE_POLICY_HASH,
        "mode": mode,
        "attestationHash": attestation_hash,
        "attestation": copy.deepcopy(attestation_payload),
    }
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise TemporalPrefetchArtifactError(
                f"Temporal cache manifest okunamadı: {error}"
            ) from error
        if existing != expected:
            raise TemporalPrefetchArtifactError(
                "Resume temporal cache mode/sürüm/attestation sözleşmesi değiştirilemez."
            )
        return
    _atomic_write_json(path, expected)


class PostEntryTemporalPrefetch:
    """Run-local cache with shadow parity and point-level fail-closed fallback."""

    def __init__(
        self, *, run_dir: str | Path, mode: str,
        bounds_by_symbol: Mapping[str, tuple[int, int]],
        funding_fetcher: Callable[[str, int, int], Mapping],
        spot_fetcher: Callable[[str, int, int], Mapping],
        spot_symbols: set[str], spot_aliases: Mapping[str, str],
        attestation_path: str | Path | None = None,
        passthrough_exceptions: tuple[type[BaseException], ...] = (),
        expected_comparison_count: int = 0,
        expected_comparison_keys: set[str] | frozenset[str] | None = None,
    ) -> None:
        self.run_dir = Path(run_dir)
        self.mode = normalize_post_entry_cache_mode(mode)
        self.bounds_by_symbol = {
            str(symbol): (int(bounds[0]), int(bounds[1]))
            for symbol, bounds in bounds_by_symbol.items()
        }
        self.funding_fetcher = funding_fetcher
        self.spot_fetcher = spot_fetcher
        self.spot_symbols = set(spot_symbols)
        self.spot_aliases = dict(spot_aliases)
        self.passthrough_exceptions = passthrough_exceptions
        self._ensure_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self._parity_lock = threading.Lock()
        self._parity = {
            family: {"keyStatuses": {}, "fallbackCount": 0,
                     "mismatchSamples": []}
            for family in ("funding", "spot")
        }
        self.expected_comparison_count = int(expected_comparison_count)
        if self.expected_comparison_count < 0:
            raise ValueError("expected_comparison_count negatif olamaz.")
        if expected_comparison_keys is None:
            derivable = {
                f"{symbol}@{minimum}"
                for symbol, (minimum, maximum) in self.bounds_by_symbol.items()
                if minimum == maximum
            }
            if len(derivable) != self.expected_comparison_count:
                raise ValueError(
                    "Birden çok cutoff içeren temporal cache workload'u "
                    "expected_comparison_keys gerektirir."
                )
            expected_comparison_keys = derivable
        self._runtime_comparison_keys = set(expected_comparison_keys)
        if len(self._runtime_comparison_keys) != self.expected_comparison_count:
            raise ValueError(
                "expected_comparison_count comparison key sayısıyla uyuşmuyor."
            )
        for key in self._runtime_comparison_keys:
            try:
                symbol, cutoff_raw = key.rsplit("@", 1)
                cutoff = int(cutoff_raw)
                minimum, maximum = self.bounds_by_symbol[symbol]
            except (KeyError, ValueError) as error:
                raise ValueError(f"Temporal cache comparison key geçersiz: {key}") from error
            if not symbol or not minimum <= cutoff <= maximum or key != f"{symbol}@{cutoff}":
                raise ValueError(f"Temporal cache comparison key bounds dışında: {key}")
        runtime_symbols = {
            key.rsplit("@", 1)[0] for key in self._runtime_comparison_keys
        }
        self._workload_comparison_keys = set(self._runtime_comparison_keys)
        self._workload_spot_resolution = {
            symbol: {
                "spotSymbol": self.spot_aliases.get(symbol, symbol),
                "available": self.spot_aliases.get(symbol, symbol) in self.spot_symbols,
            }
            for symbol in runtime_symbols
        }
        self._parity_state_lost = False
        self._attestation_payload = None
        self._attestation_hash = None
        self.funding_store = None
        self.spot_store = None
        if self.mode == "off":
            return
        self.funding_store = _SymbolJsonlStore(
            self.run_dir / FUNDING_FILENAME, validator=_validate_funding_cache_row,
        )
        self.spot_store = _SymbolJsonlStore(
            self.run_dir / SPOT_FILENAME, validator=_validate_spot_cache_row,
        )
        if self.mode == "safe":
            manifest_path = self.run_dir / MANIFEST_FILENAME
            if attestation_path is None and manifest_path.exists():
                try:
                    existing_manifest = json.loads(
                        manifest_path.read_text(encoding="utf-8")
                    )
                except (OSError, UnicodeError, json.JSONDecodeError) as error:
                    raise TemporalPrefetchArtifactError(
                        f"Temporal cache manifest okunamadı: {error}"
                    ) from error
                _raise_if_legacy_safe_attestation(
                    existing_manifest.get("attestation")
                )
                self._attestation_payload, self._attestation_hash = (
                    _validate_attestation_payload(
                        existing_manifest.get("attestation")
                    )
                )
            else:
                self._attestation_payload, self._attestation_hash = _load_attestation(
                    attestation_path
                )
            self._validate_safe_attestation_scope()
        self._initialize_manifest()
        self._restore_shadow_parity()

    def _validate_safe_attestation_scope(self) -> None:
        workload = self._attestation_payload["workload"]
        attested_keys = set(workload["comparisonKeys"])
        missing = sorted(self._runtime_comparison_keys - attested_keys)
        if missing:
            raise ValueError(
                "Post-entry cache attestation runtime comparison key'lerini "
                f"kapsamıyor: {missing[:5]}"
            )
        attested_spot = workload["spotResolutionBySymbol"]
        for symbol, expected in self._workload_spot_resolution.items():
            if attested_spot.get(symbol) != expected:
                raise ValueError(
                    "Post-entry cache attestation spot alias/catalog ile uyuşmuyor: "
                    f"{symbol}"
                )

    def _restore_shadow_parity(self) -> None:
        if self.mode != "shadow":
            return
        path = self.run_dir / PARITY_FILENAME
        if not path.exists():
            if self.funding_store._rows or self.spot_store._rows:
                self._parity_state_lost = True
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise TemporalPrefetchArtifactError(
                f"Shadow parity artifact okunamadı: {error}"
            ) from error
        if (
            payload.get("cacheVersion") != POST_ENTRY_CACHE_VERSION
            or payload.get("policyHash") != POST_ENTRY_CACHE_POLICY_HASH
            or payload.get("mode") != "shadow"
        ):
            raise TemporalPrefetchArtifactError(
                "Shadow parity artifact sürüm/politika sözleşmesi uyuşmuyor."
            )
        families = payload.get("families")
        if not isinstance(families, dict):
            raise TemporalPrefetchArtifactError("Shadow parity families eksik.")
        for family in ("funding", "spot"):
            previous = families.get(family)
            if not isinstance(previous, dict):
                raise TemporalPrefetchArtifactError(
                    f"Shadow parity {family} state eksik."
                )
            key_statuses = previous.get("keyStatuses")
            if not isinstance(key_statuses, dict) or any(
                not isinstance(key, str)
                or status not in {"MATCH", "MISMATCH", "UNVERIFIED"}
                for key, status in key_statuses.items()
            ):
                raise TemporalPrefetchArtifactError(
                    f"Shadow parity {family}.keyStatuses geçersiz."
                )
            self._parity[family]["keyStatuses"] = copy.deepcopy(key_statuses)
            fallback_count = previous.get("fallbackCount", 0)
            if (
                isinstance(fallback_count, bool)
                or not isinstance(fallback_count, int)
                or fallback_count < 0
            ):
                raise TemporalPrefetchArtifactError(
                    f"Shadow parity {family}.fallbackCount geçersiz."
                )
            self._parity[family]["fallbackCount"] = fallback_count
            samples = previous.get("mismatchSamples") or []
            if not isinstance(samples, list):
                raise TemporalPrefetchArtifactError(
                    f"Shadow parity {family}.mismatchSamples geçersiz."
                )
            self._parity[family]["mismatchSamples"] = copy.deepcopy(
                samples[:MAX_MISMATCH_SAMPLES]
            )
        previous_workload = payload.get("workload")
        if isinstance(previous_workload, dict):
            previous_keys = previous_workload.get("comparisonKeys")
            previous_spot = previous_workload.get("spotResolutionBySymbol")
            if isinstance(previous_keys, list) and isinstance(previous_spot, dict):
                self._workload_comparison_keys.update(previous_keys)
                for symbol, resolution in previous_spot.items():
                    current = self._workload_spot_resolution.get(symbol)
                    if current is not None and current != resolution:
                        raise TemporalPrefetchArtifactError(
                            f"Shadow parity spot resolution resume sırasında değişti: {symbol}"
                        )
                    self._workload_spot_resolution[symbol] = copy.deepcopy(resolution)
        self.expected_comparison_count = len(self._workload_comparison_keys)

    def _initialize_manifest(self) -> None:
        _initialize_cache_manifest(
            self.run_dir, self.mode,
            self._attestation_payload, self._attestation_hash,
        )

    def _symbol_lock(self, symbol: str) -> threading.Lock:
        with self._locks_guard:
            return self._ensure_locks.setdefault(symbol, threading.Lock())

    def _failure_row(self, symbol: str, start_ms: int, end_ms: int, reason: str) -> dict:
        return {
            "symbol": symbol, "requestedStartTimeMs": start_ms,
            "requestedEndTimeMs": end_ms, "complete": False,
            "trusted": False, "reason": reason, "records": [],
            "cacheVersion": POST_ENTRY_CACHE_VERSION,
            "policyHash": POST_ENTRY_CACHE_POLICY_HASH,
        }

    def _ensure_symbol(self, symbol: str) -> None:
        if self.mode == "off":
            return
        with self._symbol_lock(symbol):
            bounds = self.bounds_by_symbol.get(symbol)
            if bounds is None:
                return
            minimum, maximum = bounds
            if self.funding_store.get(symbol) is None:
                start = max(0, minimum - FUNDING_LOOKBACK_MS)
                try:
                    response = dict(self.funding_fetcher(symbol, start, maximum))
                    records = response.get("records")
                    trusted, reason = _validate_funding_records(records)
                    row = {
                        "symbol": symbol, "requestedStartTimeMs": start,
                        "requestedEndTimeMs": maximum,
                        "complete": response.get("complete") is True,
                        "trusted": bool(trusted and response.get("complete") is True),
                        "reason": reason, "records": records if isinstance(records, list) else [],
                        "cacheVersion": POST_ENTRY_CACHE_VERSION,
                        "policyHash": POST_ENTRY_CACHE_POLICY_HASH,
                    }
                except self.passthrough_exceptions:
                    raise
                except Exception as error:
                    row = self._failure_row(
                        symbol, start, maximum,
                        f"{type(error).__name__}: {error}",
                    )
                self.funding_store.append(row)

            if self.spot_store.get(symbol) is None:
                spot_symbol = self.spot_aliases.get(symbol, symbol)
                start = max(0, minimum - SPOT_ENDPOINT_LIMIT * SPOT_INTERVAL_MS)
                if spot_symbol not in self.spot_symbols:
                    row = {
                        "symbol": symbol, "spotSymbol": spot_symbol,
                        "requestedStartTimeMs": start,
                        "requestedEndTimeMs": maximum, "complete": True,
                        "trusted": True, "reason": "NO_SPOT_PAIR",
                        "records": [], "cacheVersion": POST_ENTRY_CACHE_VERSION,
                        "policyHash": POST_ENTRY_CACHE_POLICY_HASH,
                    }
                else:
                    try:
                        response = dict(self.spot_fetcher(spot_symbol, start, maximum))
                        records = response.get("records")
                        trusted, reason = _validate_spot_records(records)
                        row = {
                            "symbol": symbol, "spotSymbol": spot_symbol,
                            "requestedStartTimeMs": start,
                            "requestedEndTimeMs": maximum,
                            "complete": response.get("complete") is True,
                            "trusted": bool(trusted and response.get("complete") is True),
                            "reason": reason,
                            "records": records if isinstance(records, list) else [],
                            "cacheVersion": POST_ENTRY_CACHE_VERSION,
                            "policyHash": POST_ENTRY_CACHE_POLICY_HASH,
                        }
                    except self.passthrough_exceptions:
                        raise
                    except Exception as error:
                        row = self._failure_row(
                            symbol, start, maximum,
                            f"{type(error).__name__}: {error}",
                        )
                        row["spotSymbol"] = spot_symbol
                self.spot_store.append(row)

    def _cached_funding(self, symbol: str, cutoff_ms: int):
        self._ensure_symbol(symbol)
        row = self.funding_store.get(symbol)
        if not row or not row.get("trusted"):
            return False, None
        if (
            int(row["requestedStartTimeMs"]) > cutoff_ms - FUNDING_LOOKBACK_MS
            or int(row["requestedEndTimeMs"]) < cutoff_ms
        ):
            return False, None
        eligible = [
            item for item in row["records"]
            if cutoff_ms - FUNDING_LOOKBACK_MS <= int(item["fundingTime"]) <= cutoff_ms
        ]
        if not eligible:
            return False, None
        latest = eligible[-1]
        return True, float(latest["fundingRate"]) * 100

    def _cached_spot_candles(self, symbol: str, cutoff_ms: int):
        self._ensure_symbol(symbol)
        row = self.spot_store.get(symbol)
        if not row or not row.get("trusted"):
            return False, None
        if row.get("reason") == "NO_SPOT_PAIR":
            return True, "NO_SPOT_PAIR"
        if (
            int(row["requestedStartTimeMs"]) > cutoff_ms - SPOT_ENDPOINT_LIMIT * SPOT_INTERVAL_MS
            or int(row["requestedEndTimeMs"]) < cutoff_ms
        ):
            return False, None
        endpoint_window = [
            candle for candle in row["records"] if int(candle[0]) <= cutoff_ms
        ][-SPOT_ENDPOINT_LIMIT:]
        closed = [candle for candle in endpoint_window if int(candle[6]) < cutoff_ms]
        opens = [int(candle[0]) for candle in closed]
        expected_latest_open = ((int(cutoff_ms) - 1) // SPOT_INTERVAL_MS) * SPOT_INTERVAL_MS
        if not opens or opens[-1] != expected_latest_open:
            return False, None
        if any(
            current - previous != SPOT_INTERVAL_MS
            for previous, current in zip(opens, opens[1:])
        ):
            return False, None
        return True, copy.deepcopy(closed)

    def _record_parity(self, family: str, key: str, available: bool, cached, direct) -> None:
        with self._parity_lock:
            stats = self._parity[family]
            if not available:
                status = "UNVERIFIED"
                cached_hash = direct_hash = None
            elif cached == direct:
                status = "MATCH"
                cached_hash = direct_hash = None
            else:
                status = "MISMATCH"
                cached_hash = _sha256(cached)
                direct_hash = _sha256(direct)
            previous = stats["keyStatuses"].get(key)
            if previous is not None:
                if previous != status:
                    stats["keyStatuses"][key] = "MISMATCH"
                return
            stats["keyStatuses"][key] = status
            if status == "MISMATCH" and len(stats["mismatchSamples"]) < MAX_MISMATCH_SAMPLES:
                stats["mismatchSamples"].append({
                    "key": key,
                    "cachedHash": cached_hash,
                    "directHash": direct_hash,
                })

    def resolve_funding(self, symbol: str, cutoff_ms: int, direct: Callable[[], object]):
        if self.mode == "off":
            return direct()
        key = f"{symbol}@{cutoff_ms}"
        if key not in self._runtime_comparison_keys:
            raise TemporalPrefetchArtifactError(
                f"Temporal cache runtime workload dışında funding key'i: {key}"
            )
        available, cached = self._cached_funding(symbol, cutoff_ms)
        if self.mode == "shadow":
            baseline = direct()
            self._record_parity(
                "funding", key, available, cached, baseline
            )
            return baseline
        if available:
            return cached
        with self._parity_lock:
            self._parity["funding"]["fallbackCount"] += 1
        return direct()

    def resolve_spot(
        self, symbol: str, cutoff_ms: int, *,
        direct: Callable[[], tuple],
        evaluate_cached: Callable[[list], tuple],
    ) -> tuple:
        if self.mode == "off":
            return direct()
        key = f"{symbol}@{cutoff_ms}"
        if key not in self._runtime_comparison_keys:
            raise TemporalPrefetchArtifactError(
                f"Temporal cache runtime workload dışında spot key'i: {key}"
            )
        available, cached_source = self._cached_spot_candles(symbol, cutoff_ms)
        cached = None
        if available:
            cached = (
                (None, "NO_SPOT_PAIR", 0)
                if cached_source == "NO_SPOT_PAIR"
                else evaluate_cached(cached_source)
            )
        if self.mode == "shadow":
            baseline = direct()
            self._record_parity(
                "spot", key, available, cached, baseline
            )
            return baseline
        if available:
            return cached
        with self._parity_lock:
            self._parity["spot"]["fallbackCount"] += 1
        return direct()

    def finalize(self) -> dict:
        with self._parity_lock:
            families = copy.deepcopy(self._parity)
        for stats in families.values():
            statuses = list(stats["keyStatuses"].values())
            stats["matchCount"] = statuses.count("MATCH")
            stats["mismatchCount"] = statuses.count("MISMATCH")
            stats["unverifiedCount"] = statuses.count("UNVERIFIED")
            stats["comparisonCount"] = (
                stats["matchCount"] + stats["mismatchCount"]
            )
        if self.mode == "shadow":
            for stats in families.values():
                observed = len(stats["keyStatuses"])
                if self._parity_state_lost or observed != self.expected_comparison_count:
                    stats["status"] = "UNVERIFIED"
                elif stats["mismatchCount"]:
                    stats["status"] = "FAILED"
                elif stats["unverifiedCount"] or stats["comparisonCount"] == 0:
                    stats["status"] = "UNVERIFIED"
                else:
                    stats["status"] = "PASSED"
            overall = (
                "PASSED"
                if all(stats["status"] == "PASSED" for stats in families.values())
                else "FAILED"
            )
        else:
            for stats in families.values():
                stats["status"] = "RUNTIME"
            overall = "NOT_APPLICABLE"
        report = {
            "schemaVersion": ATTESTATION_SCHEMA_VERSION,
            "cacheVersion": POST_ENTRY_CACHE_VERSION,
            "policyHash": POST_ENTRY_CACHE_POLICY_HASH,
            "mode": self.mode,
            "overallStatus": overall,
            "expectedComparisonCount": self.expected_comparison_count,
            "parityStateLost": self._parity_state_lost,
            "workload": {
                "comparisonKeys": sorted(self._workload_comparison_keys),
                "spotResolutionBySymbol": copy.deepcopy(
                    self._workload_spot_resolution
                ),
            },
            "families": families,
        }
        if self.mode != "off":
            _atomic_write_json(self.run_dir / PARITY_FILENAME, report)
        return report
