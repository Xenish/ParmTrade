"""Schema-2 normalized lifecycle persistence adapters."""
from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from .payload_store import is_payload_ref


LIFECYCLE_STORAGE_SCHEMA_VERSION = "2.0"
INITIAL_SNAPSHOT_CORE_KIND = "lifecycleInitialSnapshotCore"
INITIAL_SNAPSHOT_CORE_REF_FIELD = "initialSnapshotCoreRef"
INITIAL_SNAPSHOT_PAYLOAD_REFS_FIELD = "initialSnapshotPayloadRefs"
INITIAL_SNAPSHOT_OVERLAY_FIELD = "initialSnapshotOverlay"

_PAYLOAD_REF_FIELDS = frozenset({
    "marketStructureResearchRef",
    "marketStructurePayloadRef",
    "targetAwareStructureRef",
    "downsideTargetAwareStructureRef",
})
PRE_ENTRY_OVERLAY_FIELDS = frozenset({
    # Frozen light pre-entry source projection. These fields intentionally live
    # outside the core blob so SMOKE pre-entry analysis never resolves the
    # initialSnapshotCoreRef or any heavy structure payload.
    "priceChange1hPct",
    "relativeVolume15m",
    "openInterestChange1hPct",
    "normalizedMove1h",
    "atr14_1h",
    "breakoutObservationWindow",
    "preEntryContext",
    "genesisShadow",
    "freshStructuralRecoveryShadow",
    "preEntryContextVersion",
    "featureCutoffTimeMs",
    "oiNow",
    "oi15mAgo",
    "oi30mAgo",
    "oiReturn15m",
    "absOiReturn15m",
    "oiDirection",
    "oiAcceleration15",
    "spotRvol15mNow",
    "spotRvol15m15mAgo",
    "futuresRvol15mNow",
    "futuresRvol15m15mAgo",
    "spotFuturesRvolSpread",
    "spotFuturesRvolSpreadDelta15",
    "spotPairAvailable",
    "spotObservationAvailable",
    "spotUnavailableReason",
    "spotContextState",
    "marketMedianRvol15m",
    "rvolPercentile",
    "marketUniverseCount",
    "marketRvolValidCount",
    "marketRvolCoveragePct",
    "recent30Return",
    "prior30Return",
    "nonOverlapping30mAccelerationPctPoints",
    "acceleration30",
    "variantId",
    "variantRole",
    "candidateVariantEngineVersion",
    "minPriceChange1hPct",
})
_NORMALIZED_FIELDS = frozenset({
    INITIAL_SNAPSHOT_CORE_REF_FIELD,
    INITIAL_SNAPSHOT_PAYLOAD_REFS_FIELD,
    INITIAL_SNAPSHOT_OVERLAY_FIELD,
})


class LifecycleStorageError(RuntimeError):
    pass


class LifecycleStorageContractError(LifecycleStorageError):
    pass


def is_normalized_lifecycle_record(value: Any) -> bool:
    return isinstance(value, Mapping) and _NORMALIZED_FIELDS.issubset(value)


def normalize_lifecycle_record(record: Mapping[str, Any], payload_store) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise LifecycleStorageContractError("Lifecycle record object olmalıdır.")
    output = copy.deepcopy(dict(record))
    normalized_present = _NORMALIZED_FIELDS.intersection(output)
    if "initialSnapshot" in output and normalized_present:
        raise LifecycleStorageContractError(
            "Schema 2.0 lifecycle inline initialSnapshot ile normalize alanları karıştıramaz."
        )
    if normalized_present:
        if normalized_present != _NORMALIZED_FIELDS:
            raise LifecycleStorageContractError("Normalize lifecycle alanları eksik.")
        validate_normalized_lifecycle_record(output, payload_store=payload_store)
        return output
    snapshot = output.pop("initialSnapshot", None)
    if snapshot is None:
        snapshot = {}
    if not isinstance(snapshot, Mapping):
        raise LifecycleStorageContractError("initialSnapshot object olmalıdır.")
    core: dict[str, Any] = {}
    refs: dict[str, Any] = {}
    overlay: dict[str, Any] = {}
    for key, value in snapshot.items():
        if key in _PAYLOAD_REF_FIELDS:
            if not is_payload_ref(value):
                raise LifecycleStorageContractError(f"Snapshot payload ref bozuk: {key}")
            refs[key] = copy.deepcopy(value)
        elif key in PRE_ENTRY_OVERLAY_FIELDS:
            overlay[key] = copy.deepcopy(value)
        else:
            core[key] = copy.deepcopy(value)
    core_ref = payload_store.put(INITIAL_SNAPSHOT_CORE_KIND, core)
    output.update({
        "lifecycleStorageSchemaVersion": LIFECYCLE_STORAGE_SCHEMA_VERSION,
        INITIAL_SNAPSHOT_CORE_REF_FIELD: core_ref,
        INITIAL_SNAPSHOT_PAYLOAD_REFS_FIELD: refs,
        INITIAL_SNAPSHOT_OVERLAY_FIELD: overlay,
    })
    validate_normalized_lifecycle_record(output, payload_store=payload_store)
    return output


def validate_normalized_lifecycle_record(
    record: Mapping[str, Any], *, payload_store, resolve_core: bool = True
) -> None:
    if "initialSnapshot" in record:
        raise LifecycleStorageContractError(
            "Schema 2.0 normalized lifecycle inline initialSnapshot içeremez."
        )
    if record.get("lifecycleStorageSchemaVersion") != LIFECYCLE_STORAGE_SCHEMA_VERSION:
        raise LifecycleStorageContractError("Lifecycle storage schema uyuşmuyor.")
    if not is_payload_ref(
        record.get(INITIAL_SNAPSHOT_CORE_REF_FIELD),
        payload_kind=INITIAL_SNAPSHOT_CORE_KIND,
    ):
        raise LifecycleStorageContractError("initialSnapshotCoreRef contract bozuk.")
    refs = record.get(INITIAL_SNAPSHOT_PAYLOAD_REFS_FIELD)
    overlay = record.get(INITIAL_SNAPSHOT_OVERLAY_FIELD)
    if not isinstance(refs, Mapping) or not isinstance(overlay, Mapping):
        raise LifecycleStorageContractError("Snapshot refs/overlay object olmalıdır.")
    unknown_refs = set(refs).difference(_PAYLOAD_REF_FIELDS)
    if unknown_refs:
        raise LifecycleStorageContractError(
            "Snapshot payload ref alanı tanımsız: " + ", ".join(sorted(unknown_refs))
        )
    for value in refs.values():
        if not is_payload_ref(value):
            raise LifecycleStorageContractError("Snapshot payload ref bozuk.")
    unknown_overlay = set(overlay).difference(PRE_ENTRY_OVERLAY_FIELDS)
    if unknown_overlay:
        raise LifecycleStorageContractError(
            "Snapshot overlay alanı izinli değil: " + ", ".join(sorted(unknown_overlay))
        )
    collisions = set(refs).intersection(overlay)
    if resolve_core:
        core = payload_store.resolve(record[INITIAL_SNAPSHOT_CORE_REF_FIELD])
        collisions |= set(core).intersection(refs) | set(core).intersection(overlay)
    if collisions:
        raise LifecycleStorageContractError(
            "Snapshot core/ref/overlay alan çakışması: " + ", ".join(sorted(collisions))
        )


def materialize_initial_snapshot(
    record: Mapping[str, Any],
    payload_store,
    *,
    mode: str = "FULL",
) -> dict[str, Any]:
    validate_normalized_lifecycle_record(record, payload_store=payload_store)
    normalized_mode = str(mode).upper()
    if normalized_mode not in {"CORE", "CORE_WITH_REFS", "FULL"}:
        raise ValueError("Lifecycle hydration mode CORE|CORE_WITH_REFS|FULL olmalıdır.")
    core = payload_store.resolve(record[INITIAL_SNAPSHOT_CORE_REF_FIELD])
    output = copy.deepcopy(core)
    if normalized_mode in {"CORE_WITH_REFS", "FULL"}:
        output.update(copy.deepcopy(record[INITIAL_SNAPSHOT_PAYLOAD_REFS_FIELD]))
    output.update(copy.deepcopy(record[INITIAL_SNAPSHOT_OVERLAY_FIELD]))
    if normalized_mode == "FULL":
        output = payload_store.hydrate_copy(output)
    return output


def materialize_lifecycle_record(
    record: Mapping[str, Any], payload_store, *, mode: str = "FULL"
) -> dict[str, Any]:
    output = copy.deepcopy(dict(record))
    output["initialSnapshot"] = materialize_initial_snapshot(
        output, payload_store, mode=mode
    )
    for key in (*_NORMALIZED_FIELDS, "lifecycleStorageSchemaVersion"):
        output.pop(key, None)
    return output


def normalize_lifecycle_tree(value: Any, payload_store) -> Any:
    """Normalize every mapping that owns an initialSnapshot field."""
    if isinstance(value, Mapping):
        if "initialSnapshot" in value or _NORMALIZED_FIELDS.intersection(value):
            normalized = normalize_lifecycle_record(value, payload_store)
            return {
                key: normalize_lifecycle_tree(child, payload_store)
                for key, child in normalized.items()
            }
        return {
            key: normalize_lifecycle_tree(child, payload_store)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [normalize_lifecycle_tree(child, payload_store) for child in value]
    if isinstance(value, tuple):
        return [normalize_lifecycle_tree(child, payload_store) for child in value]
    return copy.deepcopy(value)


def materialize_lifecycle_tree(value: Any, payload_store, *, mode: str = "FULL") -> Any:
    if isinstance(value, Mapping):
        if _NORMALIZED_FIELDS.issubset(value):
            materialized = materialize_lifecycle_record(value, payload_store, mode=mode)
            return {
                key: materialize_lifecycle_tree(child, payload_store, mode=mode)
                for key, child in materialized.items()
            }
        if "initialSnapshot" in value and _NORMALIZED_FIELDS.intersection(value):
            raise LifecycleStorageContractError("Inline/normalized lifecycle karışık.")
        return {
            key: materialize_lifecycle_tree(child, payload_store, mode=mode)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [materialize_lifecycle_tree(child, payload_store, mode=mode) for child in value]
    return copy.deepcopy(value)
