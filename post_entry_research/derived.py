"""Offline Stage-5 derived path builder: running state, deltas and transitions.

This module is deliberately artifact-only: no HTTP, no scanner orchestration and no
future outcomes. Market-phase production math is supplied through dependency injection.
"""
from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path

from artifact_catalog import open_artifact_text
import re
from collections.abc import Mapping as MappingABC
from typing import Mapping, Protocol

from .artifacts import (
    ArtifactIdentityConflict,
    PostEntryArtifactCorruptionError,
    PostEntryFeatureArtifactStore,
    PostEntryMarketStructureArtifactStore,
)
from .collector import (
    FEATURE_PATH_FILENAME,
    MARKET_STRUCTURE_RAW_FILENAME,
    validate_market_structure_raw_record,
    validate_post_entry_feature_record,
)
from .config import DEFAULT_POST_ENTRY_CONFIG
from .derived_artifacts import (
    DERIVED_PATH_FILENAME,
    DERIVED_SUMMARY_FILENAME,
    PostEntryDerivedArtifactStore,
    sha256_file,
    write_json_atomic,
)
from .durability import fsync_parent_directory
from .derived_config import (
    DEFAULT_POST_ENTRY_DERIVED_CONFIG,
    POST_ENTRY_DERIVED_ENGINE_VERSION,
    POST_ENTRY_DERIVED_SCHEMA_VERSION,
    PostEntryDerivedConfig,
    post_entry_derived_config_hash,
)
from .deltas import (
    LEGACY_NUMERIC_DELTA_FIELDS, NUMERIC_DELTA_FIELDS,
    PRE_ACTIVE_NUMERIC_DELTA_FIELDS, PRE_LIQUIDITY_NUMERIC_DELTA_FIELDS,
    build_numeric_deltas,
)
from .market_structure_snapshot import market_structure_summary_from_raw_record
from .models import build_lifecycle_plan, build_snapshot_identity
from .running_state import (
    PEAK_SOURCE_CANDLE,
    PEAK_SOURCE_ENTRY,
    advance_running_state,
    initialize_running_state,
)
from .transitions import build_transitions
from .structure_interaction import (
    advance_structure_interaction,
    initialize_structure_interaction,
    initialize_unavailable_structure_interaction,
    validate_structure_interaction_snapshot,
)
from market_structure_research.payload_store import (
    ResearchPayloadStore,
    validate_artifact_storage_contract,
)

_EPS = 1e-9
_LEGACY_DERIVED_SCHEMA_VERSION = "1.1"
_LEGACY_DERIVED_ENGINE_VERSION = "1.1-shadow"
_COMPAT_DERIVED_SCHEMA_VERSION = "1.2"
_COMPAT_DERIVED_ENGINE_VERSION = "1.2-shadow"

_DERIVED_TOP_KEYS = frozenset({
    "schemaVersion", "engineVersion", "configHash",
    "pathSnapshotId", "lifecycleId", "symbol", "sourceDirection",
    "entryTimeMs", "entryPrice", "analysisTimeMs", "analysisPrice",
    "minutesSinceEntry", "barsSinceEntry", "isEntrySnapshot",
    "currentReturnPct", "runningState", "deltas", "transitions",
    "structureInteraction", "temporalMarketPhase", "dataQuality", "derivedQuality",
    "missingDerivedFeatures",
})
_LEGACY_DERIVED_TOP_KEYS = _DERIVED_TOP_KEYS - {"structureInteraction"}

_RUNNING_KEYS = frozenset({
    "runningStateHistoryComplete",
    "runningMfePct", "runningMaePct",
    "runningPeakPrice", "runningPeakSource", "runningPeakObservedAtMs",
    "runningPeakCandleOpenTimeMs", "runningPeakCandleCloseTimeMs",
    "runningTroughPrice", "runningTroughSource", "runningTroughObservedAtMs",
    "runningTroughCandleOpenTimeMs", "runningTroughCandleCloseTimeMs",
    "barsSinceRunningPeak", "minutesSinceRunningPeak",
    "barsSinceRunningTrough", "minutesSinceRunningTrough",
    "givebackFromPeakPctPoints", "givebackRatio", "givebackRelativePct",
    "peakRetentionRatio", "newRunningHighThisBar", "newRunningLowThisBar",
})
_PHASE_KEYS = frozenset({
    "quality", "candidate", "phase", "confirmationCount", "reasonCodes",
    "changed", "initializedFromLegacy", "marketPhaseHistoryComplete",
    "marketPhaseVersion",
})
_ALLOWED_MARKET_PHASES = frozenset({
    "IGNITION", "EXPANSION", "ACCEPTANCE", "DECAY", "EXHAUSTION", "FAILED",
})


class MarketPhaseReplayAdapter(Protocol):
    def initialize(self, stage4_row: Mapping) -> tuple[object, Mapping]: ...
    def advance(self, state: object, stage4_row: Mapping) -> tuple[object, Mapping]: ...


class PostEntryDerivedIntegrityError(RuntimeError):
    pass


def _canonical_json(payload: Mapping) -> str:
    return json.dumps(dict(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _finite(value, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} numeric olmalıdır.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} finite olmalıdır.")
    if positive and number <= 0:
        raise ValueError(f"{name} > 0 olmalıdır.")
    return number


def _int(value, name: str, *, non_negative: bool = True) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} int olmalıdır.")
    if non_negative and value < 0:
        raise ValueError(f"{name} negatif olamaz.")
    return value


def _optional_time(value, name: str) -> int | None:
    if value is None:
        return None
    return _int(value, name)


def _strings(value, name: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(x, str) or not x for x in value):
        raise TypeError(f"{name} string list olmalıdır.")
    if len(set(value)) != len(value):
        raise ValueError(f"{name} duplicate içeremez.")
    return value


def _camel_tokens(key: str) -> list[str]:
    snake = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key).replace("-", "_").lower()
    return [token for token in snake.split("_") if token]


def _is_forbidden_derived_key(key: object) -> bool:
    if not isinstance(key, str):
        return False
    tokens = _camel_tokens(key)
    if not tokens:
        return False
    # Prefix-aware families. ``futures*`` remains valid because its first token is
    # ``futures``, not ``future``. Running/history-only MFE/MAE keys remain valid
    # because they begin with ``running``.
    if tokens[0] in {"future", "remaining"}:
        return True
    if len(tokens) >= 2 and tokens[:2] == ["final", "peak"]:
        return True
    compact = "".join(tokens)
    if compact.startswith(("shortmfe", "shortmae", "shortopportunity")):
        return True
    if len(tokens) >= 3 and tokens[:3] == ["long", "exit", "label"]:
        return True
    if len(tokens) >= 2 and tokens[:2] in (["flip", "label"], ["flip", "opportunity"]):
        return True
    if len(tokens) >= 4 and tokens[:4] == ["minutes", "until", "final", "peak"]:
        return True
    return False


def find_forbidden_derived_paths(value, path: str = "$") -> tuple[str, ...]:
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            if _is_forbidden_derived_key(key):
                found.append(child_path)
            found.extend(find_forbidden_derived_paths(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(find_forbidden_derived_paths(child, f"{path}[{index}]"))
    return tuple(found)


def _load_jsonl(path: Path) -> list[dict]:
    rows = []
    with open_artifact_text(path) as handle:
        for line_number, raw in enumerate(handle, 1):
            if not raw.strip():
                raise PostEntryArtifactCorruptionError(f"{path.name}:{line_number} boş JSONL satırı.")
            try:
                value = json.loads(raw)
            except json.JSONDecodeError as error:
                raise PostEntryArtifactCorruptionError(f"{path.name}:{line_number} bozuk JSON: {error}") from error
            if not isinstance(value, dict):
                raise PostEntryArtifactCorruptionError(f"{path.name}:{line_number} dict olmalıdır.")
            rows.append(value)
    return rows


class LazyHydratedMarketStructureMapping(MappingABC):
    """Stage-5 view that resolves compact Stage-4 rows on demand."""

    def __init__(
        self,
        compact_rows,
        payload_store,
        *,
        validator=None,
        expected_summaries=None,
    ):
        self._rows = {row["marketStructureRef"]: copy.deepcopy(row) for row in compact_rows}
        self._payload_store = payload_store
        self._validator = validator
        self._expected_summaries = copy.deepcopy(expected_summaries or {})

    def __getitem__(self, key):
        try:
            row = self._rows[key]
        except KeyError:
            raise KeyError(key) from None
        hydrated = self._payload_store.hydrate_stage4_raw_record(row)
        if self._validator is not None:
            self._validator(hydrated)
        expected_summary = self._expected_summaries.get(key)
        if (
            expected_summary is not None
            and market_structure_summary_from_raw_record(hydrated)
            != expected_summary
        ):
            raise PostEntryDerivedIntegrityError(
                f"Stage-4 feature/raw summary uyuşmuyor: {key}"
            )
        return hydrated

    def __iter__(self):
        return iter(self._rows)

    def __len__(self):
        return len(self._rows)

    def __contains__(self, key):
        return key in self._rows


_FEATURE_REF_TO_FIELD = {
    "marketStructureResearchRef": "marketStructureResearch",
    "marketStructurePayloadRef": "marketStructure",
    "targetAwareStructureRef": "targetAwareStructure",
    "downsideTargetAwareStructureRef": "downsideTargetAwareStructure",
}
_FEATURE_FIELD_TO_REF = {
    field: ref_key for ref_key, field in _FEATURE_REF_TO_FIELD.items()
}


class LazyHydratedFeatureRow(MappingABC):
    """Expose one compact Stage-4 feature row with subtree-level hydration."""

    def __init__(self, compact_row, payload_store):
        self._row = copy.deepcopy(dict(compact_row))
        self._payload_store = payload_store

    def __getitem__(self, key):
        ref_key = _FEATURE_FIELD_TO_REF.get(key)
        if ref_key is not None and ref_key in self._row:
            return self._payload_store.resolve(self._row[ref_key])
        if key in _FEATURE_REF_TO_FIELD and key in self._row:
            raise KeyError(key)
        if key not in self._row:
            raise KeyError(key)
        return self._payload_store.hydrate_copy(self._row[key])

    def __iter__(self):
        for key in self._row:
            yield _FEATURE_REF_TO_FIELD.get(key, key)

    def __len__(self):
        return len(self._row)


def _stage4_payload_store(raw_path: Path):
    metadata_path = raw_path.parent / "run_metadata.json"
    if not metadata_path.exists():
        return None
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise PostEntryDerivedIntegrityError(
            f"Stage-4 run metadata okunamadı: {error}"
        ) from error
    contract = metadata.get("artifactStorage") if isinstance(metadata, Mapping) else None
    if contract is None:
        if metadata.get("mode") == "BATCH_HISTORICAL":
            raise PostEntryDerivedIntegrityError(
                "BATCH_HISTORICAL Stage-5 input referanslı artifactStorage "
                "gerektirir; legacy inline run desteklenmiyor."
            )
        return None
    validate_artifact_storage_contract(contract)
    # Stage-5/6 already retain compact row indexes and lifecycle grouping.
    # Keep only a small lifecycle-local working set; the compact row indexes
    # already form this consumer's primary state.
    return ResearchPayloadStore(
        raw_path.parent, create=False, cache_bytes=8 * 1024 * 1024
    )


def load_and_validate_stage4_inputs(feature_path: str | Path, raw_path: str | Path) -> tuple[list[dict], Mapping[str, Mapping]]:
    feature_path = Path(feature_path)
    raw_path = Path(raw_path)
    payload_store = _stage4_payload_store(raw_path)
    # Opening stores revalidates every persisted row and duplicate identity contract.
    feature_store = PostEntryFeatureArtifactStore(
        feature_path,
        validator=validate_post_entry_feature_record,
        payload_store=payload_store,
    )
    raw_store = PostEntryMarketStructureArtifactStore(
        raw_path,
        validator=validate_market_structure_raw_record,
        payload_store=payload_store,
    )
    if payload_store is not None:
        # Constructor preflight validates semantics one row at a time.  Do not
        # retain that scan's hydrated values; downstream rows hydrate lazily.
        payload_store.clear_cache()
    compact_feature_rows = feature_store.compact_payloads_in_file_order()
    feature_rows = (
        [
            LazyHydratedFeatureRow(row, payload_store)
            for row in compact_feature_rows
        ]
        if payload_store is not None else feature_store.payloads_in_file_order()
    )
    raw_rows = (
        raw_store.compact_payloads_in_file_order()
        if payload_store is not None else raw_store.payloads_in_file_order()
    )
    expected_summaries = {
        row["marketStructureRef"]: copy.deepcopy(row["marketStructureSummary"])
        for row in feature_rows
        if row.get("marketStructureRef") is not None
    }
    raw_by_ref = (
        LazyHydratedMarketStructureMapping(
            raw_rows,
            payload_store,
            validator=validate_market_structure_raw_record,
            expected_summaries=expected_summaries,
        )
        if payload_store is not None
        else {row["marketStructureRef"]: row for row in raw_rows}
    )
    if len(raw_by_ref) != len(raw_rows):
        raise PostEntryDerivedIntegrityError("Raw MarketStructure duplicate ref içeriyor.")
    for row in feature_rows:
        ref = row.get("marketStructureRef")
        if ref is None:
            continue
        if ref not in raw_by_ref:
            raise PostEntryDerivedIntegrityError(f"Stage-4 feature ref raw artifact'te yok: {ref}")
        if payload_store is None:
            raw = raw_by_ref[ref]
            if row["marketStructureSummary"] != market_structure_summary_from_raw_record(raw):
                raise PostEntryDerivedIntegrityError(f"Stage-4 feature/raw summary uyuşmuyor: {ref}")
    return feature_rows, raw_by_ref


def _identity_projection(row: Mapping) -> dict[str, object]:
    return {key: copy.deepcopy(row[key]) for key in (
        "pathSnapshotId", "lifecycleId", "symbol", "sourceDirection", "entryTimeMs",
        "entryPrice", "analysisTimeMs", "minutesSinceEntry", "barsSinceEntry", "isEntrySnapshot",
    )}


def _delta_quality(window: Mapping) -> str:
    if window.get("available") is not True:
        return "UNAVAILABLE"
    fields = tuple(
        field for field in NUMERIC_DELTA_FIELDS if field in window
    )
    return "COMPLETE" if all(window.get(field) is not None for field in fields) else "PARTIAL"


def _running_t0(row: Mapping) -> tuple[dict[str, object], float, str]:
    state = initialize_running_state(entry_time_ms=row["entryTimeMs"], entry_price=row["entryPrice"])
    return state, 0.0, "COMPLETE"


def _phase_t0_or_advance(adapter: MarketPhaseReplayAdapter | None, phase_state, row: Mapping):
    if adapter is None:
        return phase_state, {
            "quality": "PARTIAL", "candidate": None, "phase": None,
            "confirmationCount": None,
            "reasonCodes": ["MARKET_PHASE_REPLAYER_NOT_CONFIGURED"],
            "changed": False, "initializedFromLegacy": False,
            "marketPhaseHistoryComplete": False,
            "marketPhaseVersion": row["features"].get("marketPhaseVersion"),
        }
    if phase_state is None:
        return adapter.initialize(row)
    return adapter.advance(phase_state, row)


def _force_partial_phase_history(phase: Mapping, *, reason: str) -> dict[str, object]:
    output = copy.deepcopy(dict(phase))
    output["quality"] = "PARTIAL"
    output["marketPhaseHistoryComplete"] = False
    reasons = list(output.get("reasonCodes") or [])
    if reason not in reasons:
        reasons.append(reason)
    output["reasonCodes"] = reasons
    return output


def _transition_quality(transitions: Mapping) -> str:
    if transitions.get("available") is not True:
        return "UNAVAILABLE"
    return "COMPLETE" if transitions.get("rawSetDiff", {}).get("available") is True else "PARTIAL"


def _expected_derived_quality(record: Mapping, config: PostEntryDerivedConfig) -> dict[str, str]:
    state = record["runningState"]
    phase = record["temporalMarketPhase"]
    return {
        "runningState": "COMPLETE" if state.get("runningStateHistoryComplete") is True else "PARTIAL",
        **{f"delta{window}m": _delta_quality(record["deltas"].get(f"{window}m", {})) for window in config.delta_windows_minutes},
        "marketStructureTransitions": _transition_quality(record["transitions"]),
        "marketPhaseReplay": phase.get("quality") if phase.get("quality") in {"COMPLETE", "PARTIAL"} else "PARTIAL",
    }


def _expected_missing_derived_features(record: Mapping, config: PostEntryDerivedConfig) -> list[str]:
    missing: list[str] = []
    state = record["runningState"]
    phase = record["temporalMarketPhase"]
    transitions = record["transitions"]
    if state.get("runningStateHistoryComplete") is not True:
        missing.append("RUNNING_STATE_HISTORY_INCOMPLETE")
    if (not record["isEntrySnapshot"] and transitions.get("available") is False
            and transitions.get("missingReason") == "NO_PREVIOUS_SCHEDULED_SNAPSHOT"):
        missing.append("MISSING_PREVIOUS_SCHEDULED_SNAPSHOT")
    for window in config.delta_windows_minutes:
        key = f"{window}m"
        delta = record["deltas"][key]
        if delta.get("available") is not True:
            missing.append(f"DELTA_{key.upper()}_{delta.get('missingReason')}")
    if phase.get("quality") != "COMPLETE":
        missing.append("MARKET_PHASE_REPLAY_PARTIAL")
    if phase.get("marketPhaseHistoryComplete") is False:
        if "MISSING_T0_MARKET_PHASE_STATE" in (phase.get("reasonCodes") or []):
            missing.append("MISSING_T0_MARKET_PHASE_STATE")
        elif "MARKET_PHASE_HISTORY_GAP" in (phase.get("reasonCodes") or []):
            missing.append("MARKET_PHASE_HISTORY_GAP")
    return list(dict.fromkeys(missing))


def _validate_lifecycle_source_identity(rows: list[Mapping]) -> None:
    if not rows:
        return
    first = rows[0]
    immutable = ("lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice")
    for row in rows[1:]:
        for key in immutable:
            if row.get(key) != first.get(key):
                raise PostEntryDerivedIntegrityError(f"Lifecycle source identity drift: {key}")
    if first.get("sourceDirection") != "LONG":
        raise PostEntryDerivedIntegrityError("Stage-5 current contract yalnız MAIN LONG lifecycle kabul eder.")


def build_post_entry_derived_rows(
    feature_rows: list[Mapping],
    raw_by_ref: Mapping[str, Mapping],
    *,
    phase_adapter: MarketPhaseReplayAdapter | None,
    config: PostEntryDerivedConfig = DEFAULT_POST_ENTRY_DERIVED_CONFIG,
    _inputs_validated: bool = False,
) -> list[dict]:
    if not isinstance(config, PostEntryDerivedConfig):
        raise TypeError("config PostEntryDerivedConfig olmalıdır.")
    if not isinstance(feature_rows, list):
        raise TypeError("feature_rows list olmalıdır.")
    config_hash = post_entry_derived_config_hash(config)
    original_order: list[str] = []
    by_lifecycle: dict[str, list[Mapping]] = {}
    seen_ids = set()
    for row in feature_rows:
        if not _inputs_validated:
            validate_post_entry_feature_record(row)
        path_id = row["pathSnapshotId"]
        if path_id in seen_ids:
            raise PostEntryDerivedIntegrityError(f"Duplicate pathSnapshotId: {path_id}")
        seen_ids.add(path_id)
        original_order.append(path_id)
        by_lifecycle.setdefault(row["lifecycleId"], []).append(row)

    derived_by_id: dict[str, dict] = {}
    interval_ms = config.interval_minutes * 60_000
    for lifecycle_id, lifecycle_rows in by_lifecycle.items():
        lifecycle_rows = sorted(lifecycle_rows, key=lambda row: row["analysisTimeMs"])
        _validate_lifecycle_source_identity(lifecycle_rows)
        if len({row["analysisTimeMs"] for row in lifecycle_rows}) != len(lifecycle_rows):
            raise PostEntryDerivedIntegrityError(f"Duplicate analysisTimeMs: {lifecycle_id}")
        rows_by_time = {row["analysisTimeMs"]: row for row in lifecycle_rows}
        running_state = None
        running_history_complete: bool | None = None
        phase_state = None
        phase_history_complete: bool | None = None
        interaction_states = None

        for row in lifecycle_rows:
            analysis_time = row["analysisTimeMs"]
            entry_time = row["entryTimeMs"]
            previous_time = analysis_time - interval_ms
            previous_scheduled = rows_by_time.get(previous_time)
            missing_previous_row = analysis_time > entry_time and previous_scheduled is None
            # Missing T0 does not lose a post-entry excursion bar: T+15 itself carries
            # the first post-entry candle. Missing T+15/T+30/... does.
            running_gap = missing_previous_row and previous_time > entry_time

            if row["isEntrySnapshot"]:
                if analysis_time != entry_time:
                    raise PostEntryDerivedIntegrityError("Entry snapshot analysisTime entryTime ile uyuşmuyor.")
                running_state, current_return, _ = _running_t0(row)
                running_history_complete = True
            else:
                if running_state is None:
                    running_state = initialize_running_state(entry_time_ms=entry_time, entry_price=row["entryPrice"])
                    running_history_complete = analysis_time == entry_time + interval_ms
                if running_gap:
                    running_history_complete = False
                    running_state = copy.deepcopy(running_state)
                    running_state["runningStateHistoryComplete"] = False
                running_state, current_return, current_bar_quality = advance_running_state(
                    running_state,
                    entry_time_ms=entry_time, entry_price=row["entryPrice"],
                    analysis_time_ms=analysis_time, analysis_price=row["features"]["analysisPrice"],
                    latest_closed_15m_bar=row["latestClosed15mBar"],
                    interval_minutes=config.interval_minutes,
                )
                if current_bar_quality != "COMPLETE":
                    running_history_complete = False
                running_history_complete = bool(running_history_complete and running_state.get("runningStateHistoryComplete") is True)
                running_state["runningStateHistoryComplete"] = running_history_complete

            analysis_price = _finite(row["features"]["analysisPrice"], "analysisPrice", positive=True)
            deltas = build_numeric_deltas(row, rows_by_time, windows_minutes=config.delta_windows_minutes)
            transitions = build_transitions(row, previous_scheduled, raw_by_ref=raw_by_ref)
            if row["isEntrySnapshot"]:
                interaction_states, structure_interaction = initialize_structure_interaction(
                    row, raw_by_ref=raw_by_ref
                )
            elif interaction_states is None:
                interaction_states, structure_interaction = initialize_unavailable_structure_interaction(
                    row, raw_by_ref=raw_by_ref, reason="MISSING_T0_STRUCTURE_INTERACTION_ANCHOR"
                )
            else:
                structure_interaction = advance_structure_interaction(
                    interaction_states, row, raw_by_ref=raw_by_ref
                )

            phase_state, temporal_phase = _phase_t0_or_advance(phase_adapter, phase_state, row)
            temporal_phase = copy.deepcopy(dict(temporal_phase))
            if phase_history_complete is None:
                phase_history_complete = bool(
                    row["isEntrySnapshot"]
                    and temporal_phase.get("initializedFromLegacy") is True
                    and temporal_phase.get("marketPhaseHistoryComplete") is True
                )
            elif missing_previous_row:
                phase_history_complete = False
            if temporal_phase.get("marketPhaseHistoryComplete") is False:
                phase_history_complete = False

            if phase_history_complete is False:
                if "MISSING_T0_MARKET_PHASE_STATE" in (temporal_phase.get("reasonCodes") or []):
                    temporal_phase = _force_partial_phase_history(temporal_phase, reason="MISSING_T0_MARKET_PHASE_STATE")
                elif phase_state is None:
                    # No usable initialization state exists; do not fabricate a phase.
                    temporal_phase.update({
                        "quality": "PARTIAL", "candidate": None, "phase": None,
                        "confirmationCount": None, "changed": False,
                        "initializedFromLegacy": False, "marketPhaseHistoryComplete": False,
                    })
                    reasons = list(temporal_phase.get("reasonCodes") or [])
                    if "MISSING_T0_MARKET_PHASE_STATE" not in reasons:
                        reasons.append("MISSING_T0_MARKET_PHASE_STATE")
                    temporal_phase["reasonCodes"] = reasons
                else:
                    temporal_phase = _force_partial_phase_history(temporal_phase, reason="MARKET_PHASE_HISTORY_GAP")
            else:
                temporal_phase["marketPhaseHistoryComplete"] = True

            record = {
                "schemaVersion": POST_ENTRY_DERIVED_SCHEMA_VERSION,
                "engineVersion": POST_ENTRY_DERIVED_ENGINE_VERSION,
                "configHash": config_hash,
                **_identity_projection(row),
                "analysisPrice": analysis_price,
                "currentReturnPct": current_return,
                "runningState": copy.deepcopy(running_state),
                "deltas": deltas,
                "transitions": transitions,
                "structureInteraction": structure_interaction,
                "temporalMarketPhase": temporal_phase,
                "dataQuality": "PARTIAL",
                "derivedQuality": {},
                "missingDerivedFeatures": [],
            }
            record["derivedQuality"] = _expected_derived_quality(record, config)
            record["dataQuality"] = (
                "COMPLETE"
                if record["derivedQuality"]["runningState"] == "COMPLETE"
                and record["derivedQuality"]["marketPhaseReplay"] == "COMPLETE"
                else "PARTIAL"
            )
            record["missingDerivedFeatures"] = _expected_missing_derived_features(record, config)
            validate_post_entry_derived_record(record, config=config)
            derived_by_id[row["pathSnapshotId"]] = record

        validate_lifecycle_derived_sequence(
            [derived_by_id[row["pathSnapshotId"]] for row in lifecycle_rows],
            config=config, _records_validated=True,
        )

    return [derived_by_id[path_id] for path_id in original_order]

def _validate_change(value, path: str, *, value_kind: str) -> None:
    if value is None:
        return
    if not isinstance(value, Mapping) or set(value) != {"changed", "from", "to"}:
        raise ValueError(f"{path} change contract bozuk.")
    if type(value["changed"]) is not bool:
        raise TypeError(f"{path}.changed bool olmalıdır.")

    def _validate_endpoint(endpoint, endpoint_name: str) -> None:
        if endpoint is None:
            return
        if value_kind == "str":
            if not isinstance(endpoint, str):
                raise TypeError(f"{path}.{endpoint_name} str/None olmalıdır.")
            return
        if value_kind == "bool":
            if type(endpoint) is not bool:
                raise TypeError(f"{path}.{endpoint_name} bool/None olmalıdır.")
            return
        if value_kind == "number":
            if isinstance(endpoint, bool) or not isinstance(endpoint, (int, float)):
                raise TypeError(f"{path}.{endpoint_name} numeric/None olmalıdır.")
            if not math.isfinite(float(endpoint)):
                raise ValueError(f"{path}.{endpoint_name} finite olmalıdır.")
            return
        raise ValueError(f"Unsupported transition value_kind: {value_kind}")

    _validate_endpoint(value["from"], "from")
    _validate_endpoint(value["to"], "to")
    if value["changed"] != (value["from"] != value["to"]):
        raise ValueError(f"{path}.changed from/to ile uyuşmuyor.")


def _validate_deltas(deltas: Mapping, config: PostEntryDerivedConfig) -> None:
    expected_windows = {f"{window}m" for window in config.delta_windows_minutes}
    if not isinstance(deltas, Mapping) or set(deltas) != expected_windows:
        raise ValueError("deltas window contract bozuk.")
    expected_key_contracts = {
        frozenset({"available", "missingReason", *LEGACY_NUMERIC_DELTA_FIELDS}),
        frozenset({"available", "missingReason", *PRE_LIQUIDITY_NUMERIC_DELTA_FIELDS}),
        frozenset({"available", "missingReason", *PRE_ACTIVE_NUMERIC_DELTA_FIELDS}),
        frozenset({"available", "missingReason", *NUMERIC_DELTA_FIELDS}),
    }
    for name, window in deltas.items():
        if not isinstance(window, Mapping) or frozenset(window) not in expected_key_contracts:
            raise ValueError(f"deltas.{name} key contract bozuk.")
        numeric_fields = tuple(field for field in NUMERIC_DELTA_FIELDS if field in window)
        if type(window["available"]) is not bool:
            raise TypeError(f"deltas.{name}.available bool olmalıdır.")
        if window["available"]:
            if window["missingReason"] is not None:
                raise ValueError(f"deltas.{name} available iken missingReason null olmalıdır.")
        else:
            if not isinstance(window["missingReason"], str) or not window["missingReason"]:
                raise ValueError(f"deltas.{name} unavailable reason gerektirir.")
            if any(window[field] is not None for field in numeric_fields):
                raise ValueError(f"deltas.{name} unavailable iken numeric delta olamaz.")
        for field in numeric_fields:
            value = window[field]
            if value is not None:
                _finite(value, f"deltas.{name}.{field}")


def _validate_transitions(value: Mapping) -> None:
    required = {
        "available", "missingReason", "previousPathSnapshotId", "trend", "setupType",
        "opportunityType", "scannerEligibility", "marketStructure", "rawSetDiff",
    }
    if not isinstance(value, Mapping) or set(value) != required:
        raise ValueError("transitions key contract bozuk.")
    if type(value["available"]) is not bool:
        raise TypeError("transitions.available bool olmalıdır.")

    raw = value["rawSetDiff"]
    if not isinstance(raw, Mapping) or set(raw) != {"available", "missingReason", "15m", "1h"}:
        raise ValueError("transitions.rawSetDiff contract bozuk.")
    if type(raw["available"]) is not bool:
        raise TypeError("transitions.rawSetDiff.available bool olmalıdır.")

    if not value["available"]:
        if not isinstance(value["missingReason"], str) or not value["missingReason"]:
            raise ValueError("transitions unavailable reason gerektirir.")
        if value["previousPathSnapshotId"] is not None:
            raise ValueError("transitions unavailable previousPathSnapshotId null olmalıdır.")
        for field in ("trend", "setupType", "opportunityType", "scannerEligibility", "marketStructure"):
            if value[field] is not None:
                raise ValueError(f"transitions unavailable iken {field} null olmalıdır.")
        if raw["available"] is not False:
            raise ValueError("transitions unavailable iken rawSetDiff de unavailable olmalıdır.")
        if raw["missingReason"] != value["missingReason"]:
            raise ValueError("transitions/rawSetDiff unavailable reason uyuşmuyor.")
        if raw["15m"] is not None or raw["1h"] is not None:
            raise ValueError("rawSetDiff unavailable timeframe payload null olmalıdır.")
        return

    if value["missingReason"] is not None:
        raise ValueError("transitions available missingReason null olmalıdır.")
    if not isinstance(value["previousPathSnapshotId"], str) or not value["previousPathSnapshotId"]:
        raise TypeError("transitions previousPathSnapshotId non-empty str olmalıdır.")
    for field in ("trend", "setupType", "opportunityType"):
        if value[field] is None:
            raise ValueError(f"transitions.{field} available iken null olamaz.")
        _validate_change(value[field], f"transitions.{field}", value_kind="str")
    scanner = value["scannerEligibility"]
    scanner_keys = {
        "priceGateChanged", "atrPctGateChanged", "rvolGateChanged",
        "normalizedGateChanged", "oiUsableChanged",
        "commonEligibilityChanged", "wasEligiblePrevious", "isEligibleCurrent",
        "lostThisBar", "regainedThisBar",
    }
    legacy_scanner_keys = scanner_keys - {"atrPctGateChanged"}
    if (
        not isinstance(scanner, Mapping)
        or frozenset(scanner) not in {frozenset(scanner_keys), frozenset(legacy_scanner_keys)}
        or any(type(scanner[key]) is not bool for key in scanner)
    ):
        raise ValueError("transitions.scannerEligibility contract bozuk.")
    if scanner["lostThisBar"] != (scanner["wasEligiblePrevious"] and not scanner["isEligibleCurrent"]):
        raise ValueError("eligibility lostThisBar bozuk.")
    if scanner["regainedThisBar"] != ((not scanner["wasEligiblePrevious"]) and scanner["isEligibleCurrent"]):
        raise ValueError("eligibility regainedThisBar bozuk.")
    if scanner["commonEligibilityChanged"] != (scanner["wasEligiblePrevious"] != scanner["isEligibleCurrent"]):
        raise ValueError("eligibility common change bozuk.")
    ms = value["marketStructure"]
    if not isinstance(ms, Mapping) or set(ms) != {"15m", "1h"}:
        raise ValueError("transitions.marketStructure contract bozuk.")
    legacy_tf_keys = {
        "quality", "nearestSupportState", "nearestResistanceState", "insideSupport",
        "insideResistance", "insideBullishFvg", "insideBearishFvg",
    }
    semantic_tf_keys = legacy_tf_keys | {
        "relevantKeyLevelCount", "liquidityVoidCount", "dormantImbalanceCount",
    }
    active_directional_transition_keys = {
        "nearestDirectionalSupportState", "nearestDirectionalResistanceState",
        "insideDirectionalSupport", "insideDirectionalResistance",
    }
    active_semantic_tf_keys = semantic_tf_keys | active_directional_transition_keys
    liquidity_transition_fields = {
        "liquidityPoolApproached", "buySideSweep", "buySideReclaim",
        "sellSideSweep", "sellSideReclaim", "buySideTaken", "sellSideTaken",
    }
    liquidity_tf_keys = semantic_tf_keys | liquidity_transition_fields | {"liquidityEvents"}
    active_liquidity_tf_keys = (
        active_semantic_tf_keys | liquidity_transition_fields | {"liquidityEvents"}
    )
    timeframe_key_contracts = {
        frozenset(legacy_tf_keys), frozenset(semantic_tf_keys),
        frozenset(liquidity_tf_keys), frozenset(active_semantic_tf_keys),
        frozenset(active_liquidity_tf_keys),
    }
    for tf in ("15m", "1h"):
        if not isinstance(ms[tf], Mapping) or frozenset(ms[tf]) not in timeframe_key_contracts:
            raise ValueError(f"transitions.marketStructure.{tf} contract bozuk.")
        for field in liquidity_transition_fields:
            if field in ms[tf] and type(ms[tf][field]) is not bool:
                raise TypeError(f"transitions.marketStructure.{tf}.{field} bool olmalıdır.")
        if "liquidityEvents" in ms[tf]:
            allowed_events = {
                "LIQUIDITY_POOL_APPROACHED", "BUY_SIDE_SWEEP", "BUY_SIDE_RECLAIM",
                "SELL_SIDE_SWEEP", "SELL_SIDE_RECLAIM", "BUY_SIDE_TAKEN",
                "SELL_SIDE_TAKEN",
            }
            events = ms[tf]["liquidityEvents"]
            if (
                not isinstance(events, list) or len(events) != len(set(events))
                or any(item not in allowed_events for item in events)
            ):
                raise ValueError(f"transitions.marketStructure.{tf}.liquidityEvents bozuk.")
        for field in ms[tf]:
            if field in liquidity_transition_fields or field == "liquidityEvents":
                continue
            _validate_change(
                ms[tf][field],
                f"transitions.marketStructure.{tf}.{field}",
                value_kind=(
                    "bool" if field.startswith("inside")
                    else "number" if field.endswith("Count") else "str"
                ),
            )

    if raw["available"]:
        if raw["missingReason"] is not None:
            raise ValueError("rawSetDiff available missingReason null olmalıdır.")
        for tf in ("15m", "1h"):
            item = raw[tf]
            legacy_raw_keys = {"zones", "bullishFvg", "bearishFvg"}
            semantic_raw_keys = legacy_raw_keys | {
                "directionalSupports", "directionalResistances", "actionableFvgs",
                "relevantKeyLevels", "liquidityVoids", "dormantImbalances",
            }
            raw_key_contracts = {
                frozenset(legacy_raw_keys), frozenset(semantic_raw_keys),
            }
            if not isinstance(item, Mapping) or frozenset(item) not in raw_key_contracts:
                raise ValueError(f"rawSetDiff.{tf} contract bozuk.")
            for family in item:
                diff = item[family]
                if not isinstance(diff, Mapping) or set(diff) != {"added", "removed", "persisted"}:
                    raise ValueError(f"rawSetDiff.{tf}.{family} contract bozuk.")
                for key in ("added", "removed", "persisted"):
                    _strings(diff[key], f"rawSetDiff.{tf}.{family}.{key}")
    else:
        if not isinstance(raw["missingReason"], str) or not raw["missingReason"]:
            raise ValueError("rawSetDiff unavailable reason gerektirir.")
        if raw["15m"] is not None or raw["1h"] is not None:
            raise ValueError("rawSetDiff unavailable timeframe payload null olmalıdır.")

def _validate_phase(value: Mapping) -> None:
    if not isinstance(value, Mapping) or set(value) != _PHASE_KEYS:
        raise ValueError("temporalMarketPhase contract bozuk.")
    if value["quality"] not in {"COMPLETE", "PARTIAL"}:
        raise ValueError("temporalMarketPhase.quality geçersiz.")
    for field in ("candidate", "phase"):
        item = value[field]
        if item is not None and item not in _ALLOWED_MARKET_PHASES:
            raise ValueError(f"temporalMarketPhase.{field} geçersiz market phase.")
    count = value["confirmationCount"]
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 0):
        raise TypeError("temporal phase confirmationCount non-negative int/None olmalıdır.")
    reasons = _strings(value["reasonCodes"], "temporalMarketPhase.reasonCodes")
    if type(value["changed"]) is not bool or type(value["initializedFromLegacy"]) is not bool:
        raise TypeError("temporal phase flags bool olmalıdır.")
    if type(value["marketPhaseHistoryComplete"]) is not bool:
        raise TypeError("marketPhaseHistoryComplete bool olmalıdır.")
    version = value["marketPhaseVersion"]
    if version is not None:
        if not isinstance(version, str):
            raise TypeError("marketPhaseVersion str/None olmalıdır.")
        if not version.strip():
            raise ValueError("marketPhaseVersion non-empty str olmalıdır.")
    if value["quality"] == "COMPLETE":
        if not value["marketPhaseHistoryComplete"]:
            raise ValueError("COMPLETE MarketPhase complete history gerektirir.")
        if value["phase"] is None or value["candidate"] is None or value["confirmationCount"] is None:
            raise ValueError("COMPLETE MarketPhase phase/candidate/confirmationCount gerektirir.")
        if version is None:
            raise ValueError("COMPLETE MarketPhase marketPhaseVersion gerektirir.")
    if not value["marketPhaseHistoryComplete"] and value["quality"] != "PARTIAL":
        raise ValueError("MarketPhase history incomplete iken quality PARTIAL olmalıdır.")
    if value["initializedFromLegacy"]:
        if not value["marketPhaseHistoryComplete"] or value["phase"] is None:
            raise ValueError("Legacy phase initialization complete phase state gerektirir.")
        if "MISSING_T0_MARKET_PHASE_STATE" in reasons:
            raise ValueError("Legacy initialized phase missing-T0 reason taşıyamaz.")
    if "MISSING_T0_MARKET_PHASE_STATE" in reasons:
        if (value["candidate"] is not None or value["phase"] is not None
                or value["confirmationCount"] is not None or value["changed"]
                or value["initializedFromLegacy"] or value["marketPhaseHistoryComplete"]):
            raise ValueError("Missing T0 phase state null/partial contract bozuk.")
    if "MARKET_PHASE_HISTORY_GAP" in reasons and value["marketPhaseHistoryComplete"]:
        raise ValueError("MARKET_PHASE_HISTORY_GAP complete history ile birlikte olamaz.")

def validate_post_entry_derived_record(record: Mapping, *, config: PostEntryDerivedConfig = DEFAULT_POST_ENTRY_DERIVED_CONFIG) -> None:
    if not isinstance(record, Mapping):
        raise ValueError("Post-entry derived record mapping olmalıdır.")
    current_contract = (
        record.get("schemaVersion") == POST_ENTRY_DERIVED_SCHEMA_VERSION
        and record.get("engineVersion") == POST_ENTRY_DERIVED_ENGINE_VERSION
    )
    compatible_current_shape_contract = (
        record.get("schemaVersion") == _COMPAT_DERIVED_SCHEMA_VERSION
        and record.get("engineVersion") == _COMPAT_DERIVED_ENGINE_VERSION
    )
    legacy_contract = (
        record.get("schemaVersion") == _LEGACY_DERIVED_SCHEMA_VERSION
        and record.get("engineVersion") == _LEGACY_DERIVED_ENGINE_VERSION
    )
    if not current_contract and not compatible_current_shape_contract and not legacy_contract:
        raise ValueError("Derived version contract uyuşmuyor.")
    current_shape_contract = current_contract or compatible_current_shape_contract
    expected_top_keys = _DERIVED_TOP_KEYS if current_shape_contract else _LEGACY_DERIVED_TOP_KEYS
    if set(record) != expected_top_keys:
        raise ValueError("Post-entry derived record key contract bozuk.")
    if record["configHash"] != post_entry_derived_config_hash(config):
        raise ValueError("Derived configHash uyuşmuyor.")
    if record["sourceDirection"] != "LONG":
        raise ValueError("Derived current contract yalnız LONG sourceDirection destekler.")
    plan = build_lifecycle_plan(
        record["lifecycleId"], record["symbol"], record["sourceDirection"],
        record["entryTimeMs"], record["entryPrice"], DEFAULT_POST_ENTRY_CONFIG,
    )
    identity = build_snapshot_identity(plan, record["analysisTimeMs"], DEFAULT_POST_ENTRY_CONFIG).to_dict()
    for key in (
        "pathSnapshotId", "lifecycleId", "symbol", "sourceDirection", "entryTimeMs",
        "entryPrice", "analysisTimeMs", "minutesSinceEntry", "barsSinceEntry", "isEntrySnapshot",
    ):
        if record[key] != identity[key]:
            raise ValueError(f"Derived identity Stage-1 contract ile uyuşmuyor: {key}")
    analysis_price = _finite(record["analysisPrice"], "analysisPrice", positive=True)
    entry_price = _finite(record["entryPrice"], "entryPrice", positive=True)
    expected_return = 0.0 if record["isEntrySnapshot"] else (analysis_price / entry_price - 1.0) * 100.0
    current_return = _finite(record["currentReturnPct"], "currentReturnPct")
    if not math.isclose(current_return, expected_return, rel_tol=0.0, abs_tol=1e-9):
        raise ValueError("currentReturnPct entry/analysisPrice ile uyuşmuyor.")

    state = record["runningState"]
    if not isinstance(state, Mapping) or set(state) != _RUNNING_KEYS:
        raise ValueError("runningState key contract bozuk.")
    if type(state["runningStateHistoryComplete"]) is not bool:
        raise TypeError("runningStateHistoryComplete bool olmalıdır.")
    mfe = _finite(state["runningMfePct"], "runningMfePct")
    mae = _finite(state["runningMaePct"], "runningMaePct")
    peak = _finite(state["runningPeakPrice"], "runningPeakPrice", positive=True)
    trough = _finite(state["runningTroughPrice"], "runningTroughPrice", positive=True)
    if mfe < -_EPS or mae > _EPS:
        raise ValueError("MFE >= 0 ve MAE <= 0 olmalıdır.")
    expected_mfe = max(0.0, (peak / entry_price - 1.0) * 100.0)
    expected_mae = min(0.0, (trough / entry_price - 1.0) * 100.0)
    if not math.isclose(mfe, expected_mfe, rel_tol=0.0, abs_tol=1e-9):
        raise ValueError("runningMfePct peak price ile uyuşmuyor.")
    if not math.isclose(mae, expected_mae, rel_tol=0.0, abs_tol=1e-9):
        raise ValueError("runningMaePct trough price ile uyuşmuyor.")
    if peak + _EPS < entry_price or trough - _EPS > entry_price or peak + _EPS < analysis_price or trough - _EPS > analysis_price:
        raise ValueError("running peak/trough price bounds bozuk.")
    for prefix in ("Peak", "Trough"):
        source = state[f"running{prefix}Source"]
        observed = _int(state[f"running{prefix}ObservedAtMs"], f"running{prefix}ObservedAtMs")
        if source not in {PEAK_SOURCE_ENTRY, PEAK_SOURCE_CANDLE}:
            raise ValueError(f"running{prefix}Source geçersiz.")
        open_time = _optional_time(state[f"running{prefix}CandleOpenTimeMs"], f"running{prefix}CandleOpenTimeMs")
        close_time = _optional_time(state[f"running{prefix}CandleCloseTimeMs"], f"running{prefix}CandleCloseTimeMs")
        if source == PEAK_SOURCE_ENTRY:
            if observed != record["entryTimeMs"] or open_time is not None or close_time is not None:
                raise ValueError(f"{prefix} ENTRY_ANCHOR time contract bozuk.")
        else:
            if open_time is None or close_time is None or not (open_time <= close_time < observed <= record["analysisTimeMs"]):
                raise ValueError(f"{prefix} CANDLE time contract bozuk.")
        elapsed = record["analysisTimeMs"] - observed
        expected_minutes = elapsed // 60_000
        expected_bars = elapsed // (config.interval_minutes * 60_000)
        if elapsed < 0 or elapsed % (config.interval_minutes * 60_000) != 0:
            raise ValueError(f"{prefix} observedAt schedule hizası bozuk.")
        if state[f"minutesSinceRunning{prefix}"] != expected_minutes or state[f"barsSinceRunning{prefix}"] != expected_bars:
            raise ValueError(f"{prefix} age fields observedAt ile uyuşmuyor.")
    for flag in ("newRunningHighThisBar", "newRunningLowThisBar"):
        if type(state[flag]) is not bool:
            raise TypeError(f"{flag} bool olmalıdır.")
    giveback = _finite(state["givebackFromPeakPctPoints"], "givebackFromPeakPctPoints")
    expected_giveback = mfe - current_return
    if giveback < -_EPS or not math.isclose(giveback, expected_giveback, rel_tol=0.0, abs_tol=1e-9):
        raise ValueError("giveback formula bozuk.")
    ratio = state["givebackRatio"]
    relative = state["givebackRelativePct"]
    retention = state["peakRetentionRatio"]
    if mfe <= _EPS:
        if ratio is not None or relative is not None or retention is not None:
            raise ValueError("MFE zero iken giveback/retention ratio null olmalıdır.")
    else:
        if not math.isclose(_finite(ratio, "givebackRatio"), giveback / mfe, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError("givebackRatio bozuk.")
        if not math.isclose(_finite(relative, "givebackRelativePct"), (giveback / mfe) * 100.0, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError("givebackRelativePct bozuk.")
        if not math.isclose(_finite(retention, "peakRetentionRatio"), current_return / mfe, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError("peakRetentionRatio bozuk.")

    _validate_deltas(record["deltas"], config)
    _validate_transitions(record["transitions"])
    if current_shape_contract:
        validate_structure_interaction_snapshot(
            record["structureInteraction"], analysis_time_ms=record["analysisTimeMs"]
        )
    _validate_phase(record["temporalMarketPhase"])
    phase = record["temporalMarketPhase"]
    if phase["initializedFromLegacy"] and not record["isEntrySnapshot"]:
        raise ValueError("Legacy MarketPhase initialization yalnız T0 snapshot'ta olabilir.")
    if record["dataQuality"] not in {"COMPLETE", "PARTIAL"}:
        raise ValueError("derived dataQuality COMPLETE/PARTIAL olmalıdır.")
    expected_quality_keys = {
        "runningState", "marketStructureTransitions", "marketPhaseReplay",
        *(f"delta{window}m" for window in config.delta_windows_minutes),
    }
    if not isinstance(record["derivedQuality"], Mapping) or set(record["derivedQuality"]) != expected_quality_keys:
        raise ValueError("derivedQuality contract bozuk.")
    for key, value in record["derivedQuality"].items():
        if value not in {"COMPLETE", "PARTIAL", "UNAVAILABLE"}:
            raise ValueError(f"derivedQuality.{key} geçersiz.")
    expected_quality = _expected_derived_quality(record, config)
    if dict(record["derivedQuality"]) != expected_quality:
        raise ValueError("derivedQuality persisted payload'dan yeniden türetilen kalite ile uyuşmuyor.")
    expected_overall = (
        "COMPLETE"
        if expected_quality["runningState"] == "COMPLETE" and expected_quality["marketPhaseReplay"] == "COMPLETE"
        else "PARTIAL"
    )
    if record["dataQuality"] != expected_overall:
        raise ValueError("derived dataQuality family quality contract ile uyuşmuyor.")
    missing = _strings(record["missingDerivedFeatures"], "missingDerivedFeatures")
    expected_missing = _expected_missing_derived_features(record, config)
    if missing != expected_missing:
        raise ValueError("missingDerivedFeatures persisted derived state ile uyuşmuyor.")
    forbidden = find_forbidden_derived_paths(record)
    if forbidden:
        raise ValueError(f"Stage-5 derived future-label leakage: {forbidden}")
    _canonical_json(record)


def validate_lifecycle_derived_sequence(
    records: list[Mapping], *,
    config: PostEntryDerivedConfig = DEFAULT_POST_ENTRY_DERIVED_CONFIG,
    _records_validated: bool = False,
) -> None:
    if not records:
        return
    ordered = sorted(records, key=lambda row: row["analysisTimeMs"])
    if [row["analysisTimeMs"] for row in records] != [row["analysisTimeMs"] for row in ordered]:
        raise ValueError("Derived lifecycle sequence analysisTime ASC olmalıdır.")
    if len({row["analysisTimeMs"] for row in records}) != len(records):
        raise ValueError("Derived lifecycle duplicate analysisTime içeriyor.")
    if not _records_validated:
        for row in records:
            validate_post_entry_derived_record(row, config=config)
    first = records[0]
    immutable = ("lifecycleId", "symbol", "sourceDirection", "entryTimeMs", "entryPrice", "configHash")
    for row in records[1:]:
        for key in immutable:
            if row[key] != first[key]:
                raise ValueError(f"Derived lifecycle identity drift: {key}")
    if first["analysisTimeMs"] == first["entryTimeMs"]:
        state = first["runningState"]
        if (
            first["currentReturnPct"] != 0.0 or state["runningMfePct"] != 0.0 or state["runningMaePct"] != 0.0
            or state["runningPeakPrice"] != first["entryPrice"] or state["runningTroughPrice"] != first["entryPrice"]
            or state["newRunningHighThisBar"] or state["newRunningLowThisBar"]
            or state["runningStateHistoryComplete"] is not True
        ):
            raise ValueError("T0 entry-anchor running state bozuk.")

    by_time = {row["analysisTimeMs"]: row for row in records}
    interval_ms = config.interval_minutes * 60_000
    previous = None
    running_history_was_incomplete = False
    phase_history_was_incomplete = False
    for row in records:
        state = row["runningState"]
        phase = row["temporalMarketPhase"]
        previous_time = row["analysisTimeMs"] - interval_ms
        missing_previous = row["analysisTimeMs"] > row["entryTimeMs"] and previous_time not in by_time
        running_gap = missing_previous and previous_time > row["entryTimeMs"]

        if running_history_was_incomplete and state["runningStateHistoryComplete"]:
            raise ValueError("runningStateHistoryComplete false olduktan sonra tekrar true olamaz.")
        if running_gap and state["runningStateHistoryComplete"]:
            raise ValueError("Missing post-entry snapshot sonrası running state COMPLETE olamaz.")
        if not state["runningStateHistoryComplete"]:
            running_history_was_incomplete = True

        if phase_history_was_incomplete and phase["marketPhaseHistoryComplete"]:
            raise ValueError("marketPhaseHistoryComplete false olduktan sonra tekrar true olamaz.")
        if missing_previous and phase["marketPhaseHistoryComplete"]:
            raise ValueError("Missing scheduled snapshot sonrası MarketPhase history COMPLETE olamaz.")
        if not phase["marketPhaseHistoryComplete"]:
            phase_history_was_incomplete = True

        if previous is not None:
            pstate = previous["runningState"]
            if state["runningMfePct"] + _EPS < pstate["runningMfePct"]:
                raise ValueError("runningMfePct lifecycle boyunca azalıyor.")
            if state["runningMaePct"] - _EPS > pstate["runningMaePct"]:
                raise ValueError("runningMaePct lifecycle boyunca iyileşiyor.")
            if state["runningPeakPrice"] + _EPS < pstate["runningPeakPrice"]:
                raise ValueError("runningPeakPrice azalıyor.")
            if state["runningTroughPrice"] - _EPS > pstate["runningTroughPrice"]:
                raise ValueError("runningTroughPrice artıyor.")
            if state["newRunningHighThisBar"]:
                if not state["runningPeakPrice"] > pstate["runningPeakPrice"] or state["runningPeakObservedAtMs"] != row["analysisTimeMs"]:
                    raise ValueError("newRunningHighThisBar peak update ile uyuşmuyor.")
            elif state["runningPeakPrice"] != pstate["runningPeakPrice"]:
                raise ValueError("newRunningHighThisBar=false iken peak değişmiş.")
            if state["newRunningLowThisBar"]:
                if not state["runningTroughPrice"] < pstate["runningTroughPrice"] or state["runningTroughObservedAtMs"] != row["analysisTimeMs"]:
                    raise ValueError("newRunningLowThisBar trough update ile uyuşmuyor.")
            elif state["runningTroughPrice"] != pstate["runningTroughPrice"]:
                raise ValueError("newRunningLowThisBar=false iken trough değişmiş.")

        for window in config.delta_windows_minutes:
            target = row["analysisTimeMs"] - window * 60_000
            delta = row["deltas"][f"{window}m"]
            expected_available = target >= row["entryTimeMs"] and target in by_time
            if delta["available"] != expected_available:
                raise ValueError(f"Delta {window}m availability exact-time source ile uyuşmuyor.")
        expected_transition = previous_time >= row["entryTimeMs"] and previous_time in by_time
        if row["transitions"]["available"] != expected_transition:
            raise ValueError("Transition availability previous scheduled snapshot ile uyuşmuyor.")
        if row["analysisTimeMs"] > row["entryTimeMs"] and "FIRST_COMPLETE_OBSERVATION" in phase["reasonCodes"]:
            raise ValueError("Market phase her point'te FIRST_COMPLETE_OBSERVATION ile resetlenemez.")
        if first["analysisTimeMs"] > first["entryTimeMs"] and row is first:
            if phase["initializedFromLegacy"] or phase["marketPhaseHistoryComplete"]:
                raise ValueError("T0 eksik lifecycle MarketPhase legacy state ile initialize edilemez.")
            if "MISSING_T0_MARKET_PHASE_STATE" not in phase["reasonCodes"]:
                raise ValueError("T0 eksik lifecycle missing-T0 MarketPhase reason gerektirir.")
        previous = row

def _derived_summary(
    *,
    rows: list[Mapping],
    feature_path: Path,
    raw_path: Path,
    derived_path: Path,
    config: PostEntryDerivedConfig,
    parity_checked: int = 0,
    parity_mismatch: int = 0,
) -> dict[str, object]:
    windows = {f"{window}m": 0 for window in config.delta_windows_minutes}
    phase_complete = 0
    running_complete = 0
    lifecycle_ids = set()
    for row in rows:
        lifecycle_ids.add(row["lifecycleId"])
        if row["derivedQuality"]["runningState"] == "COMPLETE":
            running_complete += 1
        if row["derivedQuality"]["marketPhaseReplay"] == "COMPLETE":
            phase_complete += 1
        for window in config.delta_windows_minutes:
            if row["deltas"][f"{window}m"]["available"]:
                windows[f"{window}m"] += 1
    return {
        "schemaVersion": POST_ENTRY_DERIVED_SCHEMA_VERSION,
        "engineVersion": POST_ENTRY_DERIVED_ENGINE_VERSION,
        "configHash": post_entry_derived_config_hash(config),
        "lifecycleCount": len(lifecycle_ids),
        "derivedRowCount": len(rows),
        "completeRunningStateCount": running_complete,
        "deltaAvailabilityCounts": windows,
        "marketPhaseReplayCount": phase_complete,
        "marketPhaseReplayPartialCount": len(rows) - phase_complete,
        "finalMfeParityCheckedCount": parity_checked,
        "finalMfeParityMismatchCount": parity_mismatch,
        "inputFeatureArtifactSha256": sha256_file(feature_path),
        "inputMarketStructureIndexSha256": sha256_file(raw_path),
        "derivedArtifactSha256": sha256_file(derived_path),
    }


def run_post_entry_derived_pass(
    *,
    run_dir: str | Path,
    phase_adapter: MarketPhaseReplayAdapter | None,
    config: PostEntryDerivedConfig = DEFAULT_POST_ENTRY_DERIVED_CONFIG,
    rebuild: bool = True,
) -> dict[str, object]:
    run_dir = Path(run_dir)
    feature_path = run_dir / FEATURE_PATH_FILENAME
    raw_path = run_dir / MARKET_STRUCTURE_RAW_FILENAME
    feature_rows, raw_by_ref = load_and_validate_stage4_inputs(feature_path, raw_path)
    derived_rows = build_post_entry_derived_rows(
        feature_rows, raw_by_ref, phase_adapter=phase_adapter, config=config,
        _inputs_validated=True,
    )

    derived_path = run_dir / DERIVED_PATH_FILENAME
    if rebuild:
        tmp_path = derived_path.with_suffix(derived_path.suffix + ".rebuild")
        try:
            if tmp_path.exists():
                tmp_path.unlink()
            store = PostEntryDerivedArtifactStore(tmp_path, validator=lambda row: validate_post_entry_derived_record(row, config=config))
            store.append_many(derived_rows)
            os.replace(tmp_path, derived_path)
            fsync_parent_directory(derived_path)
        finally:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
    else:
        store = PostEntryDerivedArtifactStore(derived_path, validator=lambda row: validate_post_entry_derived_record(row, config=config))
        expected_ids = {row["pathSnapshotId"] for row in derived_rows}
        extra = set(store.keys()) - expected_ids
        if extra:
            raise PostEntryDerivedIntegrityError(f"Derived artifact stale extra IDs içeriyor: {sorted(extra)}")
        for row in derived_rows:
            store.append_if_absent(row)

    # Re-open durable output and validate both rows and lifecycle sequences.
    durable_rows = _load_jsonl(derived_path)
    if [row["pathSnapshotId"] for row in durable_rows] != [row["pathSnapshotId"] for row in derived_rows]:
        raise PostEntryDerivedIntegrityError("Derived artifact Stage-4 input order'ını korumuyor.")
    if [_canonical_json(row) for row in durable_rows] != [_canonical_json(row) for row in derived_rows]:
        raise PostEntryDerivedIntegrityError("Persisted derived artifact generated payload ile exact uyuşmuyor.")
    summary = _derived_summary(
        rows=durable_rows, feature_path=feature_path, raw_path=raw_path,
        derived_path=derived_path, config=config,
    )
    write_json_atomic(run_dir / DERIVED_SUMMARY_FILENAME, summary)
    return summary


def validate_post_entry_derived_summary(
    summary: Mapping, *, feature_path: str | Path, raw_path: str | Path,
    derived_path: str | Path, config: PostEntryDerivedConfig = DEFAULT_POST_ENTRY_DERIVED_CONFIG,
) -> None:
    required = {
        "schemaVersion", "engineVersion", "configHash", "lifecycleCount",
        "derivedRowCount", "completeRunningStateCount", "deltaAvailabilityCounts",
        "marketPhaseReplayCount", "marketPhaseReplayPartialCount",
        "finalMfeParityCheckedCount", "finalMfeParityMismatchCount",
        "inputFeatureArtifactSha256", "inputMarketStructureIndexSha256",
        "derivedArtifactSha256",
    }
    if not isinstance(summary, Mapping) or set(summary) != required:
        raise ValueError("post_entry_derived_summary key contract bozuk.")
    current_contract = (
        summary.get("schemaVersion") == POST_ENTRY_DERIVED_SCHEMA_VERSION
        and summary.get("engineVersion") == POST_ENTRY_DERIVED_ENGINE_VERSION
    )
    compatible_contract = (
        summary.get("schemaVersion") == _COMPAT_DERIVED_SCHEMA_VERSION
        and summary.get("engineVersion") == _COMPAT_DERIVED_ENGINE_VERSION
    )
    legacy_contract = (
        summary.get("schemaVersion") == _LEGACY_DERIVED_SCHEMA_VERSION
        and summary.get("engineVersion") == _LEGACY_DERIVED_ENGINE_VERSION
    )
    if not current_contract and not compatible_contract and not legacy_contract:
        raise ValueError("Derived summary version contract uyuşmuyor.")
    if summary["configHash"] != post_entry_derived_config_hash(config):
        raise ValueError("Derived summary configHash uyuşmuyor.")
    for key in (
        "lifecycleCount", "derivedRowCount", "completeRunningStateCount",
        "marketPhaseReplayCount", "marketPhaseReplayPartialCount",
        "finalMfeParityCheckedCount", "finalMfeParityMismatchCount",
    ):
        value = summary[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise TypeError(f"Derived summary {key} non-negative int olmalıdır.")
    windows = summary["deltaAvailabilityCounts"]
    expected_windows = {f"{w}m" for w in config.delta_windows_minutes}
    if not isinstance(windows, Mapping) or set(windows) != expected_windows:
        raise ValueError("Derived summary deltaAvailabilityCounts contract bozuk.")
    for key, value in windows.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise TypeError(f"Derived summary delta count {key} non-negative int olmalıdır.")
    expected_hashes = {
        "inputFeatureArtifactSha256": sha256_file(feature_path),
        "inputMarketStructureIndexSha256": sha256_file(raw_path),
        "derivedArtifactSha256": sha256_file(derived_path),
    }
    for key, expected in expected_hashes.items():
        if summary[key] != expected:
            raise ValueError(f"Derived summary hash binding uyuşmuyor: {key}")


def load_and_validate_stage5_outputs(
    *, run_dir: str | Path, config: PostEntryDerivedConfig = DEFAULT_POST_ENTRY_DERIVED_CONFIG,
) -> tuple[list[dict], dict]:
    run_dir = Path(run_dir)
    derived_path = run_dir / DERIVED_PATH_FILENAME
    summary_path = run_dir / DERIVED_SUMMARY_FILENAME
    store = PostEntryDerivedArtifactStore(
        derived_path, validator=lambda row: validate_post_entry_derived_record(row, config=config)
    )
    rows = store.payloads_in_file_order()
    groups: dict[str, list[Mapping]] = {}
    for row in rows:
        groups.setdefault(row["lifecycleId"], []).append(row)
    for lifecycle_rows in groups.values():
        validate_lifecycle_derived_sequence(
            lifecycle_rows, config=config, _records_validated=True
        )
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise PostEntryDerivedIntegrityError(f"Derived summary okunamadı: {error}") from error
    validate_post_entry_derived_summary(
        summary, feature_path=run_dir / FEATURE_PATH_FILENAME, raw_path=run_dir / MARKET_STRUCTURE_RAW_FILENAME,
        derived_path=derived_path, config=config,
    )
    if summary["derivedRowCount"] != len(rows) or summary["lifecycleCount"] != len(groups):
        raise PostEntryDerivedIntegrityError("Derived summary count binding uyuşmuyor.")
    return rows, summary
