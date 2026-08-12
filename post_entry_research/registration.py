"""Registration boundary between main lifecycle results and Stage-3 trackers."""
from __future__ import annotations

from dataclasses import dataclass

from .config import DEFAULT_POST_ENTRY_CONFIG, PostEntryConfig
from .models import build_lifecycle_plan
from .tracker import (
    PostEntryTrackerRepository, TrackerIdentityConflict, UnknownPostEntryLifecycle,
)

REGISTRATION_REGISTERED = "REGISTERED"
REGISTRATION_ALREADY_REGISTERED = "ALREADY_REGISTERED"
REGISTRATION_SKIPPED_DISABLED = "SKIPPED_DISABLED"
REGISTRATION_SKIPPED_NOT_NEW = "SKIPPED_NOT_NEW"
REGISTRATION_SKIPPED_NOT_LONG = "SKIPPED_NOT_LONG"
REGISTRATION_SKIPPED_CANDIDATE_VARIANT = "SKIPPED_CANDIDATE_VARIANT"

SOURCE_MAIN = "MAIN"
SOURCE_CANDIDATE_VARIANT = "CANDIDATE_VARIANT"


class InvalidLifecycleRegistration(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class RegistrationResult:
    status: str
    lifecycle_id: str | None
    symbol: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "lifecycleId": self.lifecycle_id,
            "symbol": self.symbol,
        }


def _required(payload: dict[str, object], key: str) -> object:
    value = payload.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise InvalidLifecycleRegistration(f"Lifecycle registration alanı eksik/geçersiz: {key}")
    return value


def register_post_entry_lifecycle(
    lifecycle_result: dict[str, object],
    repository: PostEntryTrackerRepository,
    config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG,
    *,
    source_kind: str = SOURCE_MAIN,
) -> RegistrationResult:
    if not isinstance(lifecycle_result, dict):
        raise TypeError("lifecycle_result dict olmalıdır.")
    if not isinstance(repository, PostEntryTrackerRepository):
        raise TypeError("repository PostEntryTrackerRepository olmalıdır.")
    if source_kind not in {SOURCE_MAIN, SOURCE_CANDIDATE_VARIANT}:
        raise ValueError("source_kind MAIN veya CANDIDATE_VARIANT olmalıdır.")
    if repository.config != config:
        raise ValueError("repository config ile registration config aynı olmalıdır.")
    if not config.enabled:
        return RegistrationResult(REGISTRATION_SKIPPED_DISABLED, None, lifecycle_result.get("symbol"))
    if source_kind != SOURCE_MAIN:
        return RegistrationResult(
            REGISTRATION_SKIPPED_CANDIDATE_VARIANT,
            lifecycle_result.get("signalId"), lifecycle_result.get("symbol"),
        )
    if lifecycle_result.get("signalEvent") != "NEW":
        return RegistrationResult(
            REGISTRATION_SKIPPED_NOT_NEW,
            lifecycle_result.get("signalId"), lifecycle_result.get("symbol"),
        )

    # If a lifecycle id already exists, even a direction mutation is an
    # identity conflict rather than a harmless "not long" skip.  A brand-new
    # SHORT remains outside Stage-3 production registration.
    lifecycle_id_candidate = lifecycle_result.get("signalId")
    if lifecycle_id_candidate is not None:
        try:
            existing = repository.get(lifecycle_id_candidate)
        except (UnknownPostEntryLifecycle, TypeError, ValueError):
            existing = None
        if existing is not None:
            incoming_identity = (
                lifecycle_result.get("symbol"), lifecycle_result.get("signalDirection"),
                lifecycle_result.get("signalTimeMs"), lifecycle_result.get("signalPrice"),
            )
            existing_identity = (
                existing.symbol, existing.source_direction, existing.entry_time_ms,
                existing.entry_price,
            )
            if incoming_identity != existing_identity:
                raise TrackerIdentityConflict(
                    f"Aynı lifecycleId farklı immutable kimlikle geldi: {lifecycle_id_candidate}"
                )

    if lifecycle_result.get("signalDirection") != "LONG":
        return RegistrationResult(
            REGISTRATION_SKIPPED_NOT_LONG,
            lifecycle_result.get("signalId"), lifecycle_result.get("symbol"),
        )

    lifecycle_id = _required(lifecycle_result, "signalId")
    symbol = _required(lifecycle_result, "symbol")
    direction = _required(lifecycle_result, "signalDirection")
    entry_time_ms = _required(lifecycle_result, "signalTimeMs")
    entry_price = _required(lifecycle_result, "signalPrice")
    try:
        plan = build_lifecycle_plan(
            lifecycle_id, symbol, direction, entry_time_ms, entry_price, config
        )
    except (TypeError, ValueError) as error:
        raise InvalidLifecycleRegistration(str(error)) from error
    status = repository.register_plan(plan)
    return RegistrationResult(status, plan.lifecycle_id, plan.symbol)


def register_main_lifecycle_results(
    lifecycle_results: list[dict[str, object]] | tuple[dict[str, object], ...],
    repository: PostEntryTrackerRepository,
    config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG,
) -> tuple[RegistrationResult, ...]:
    results = []
    for item in lifecycle_results:
        result = register_post_entry_lifecycle(item, repository, config, source_kind=SOURCE_MAIN)
        results.append(result)
    return tuple(results)


def register_main_lifecycles_from_timeline(
    timeline: list[dict[str, object]],
    repository: PostEntryTrackerRepository,
    config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG,
) -> tuple[RegistrationResult, ...]:
    """Register only NEW main lifecycle results already materialized on timeline rows."""
    results: list[RegistrationResult] = []
    for row in sorted(timeline, key=lambda item: str(item.get("effectiveTimeUtc") or "")):
        if row.get("status") != "COMPLETED":
            continue
        lifecycle_results = row.get("lifecycleResults") or []
        if not isinstance(lifecycle_results, list):
            raise InvalidLifecycleRegistration("timeline lifecycleResults list olmalıdır.")
        results.extend(register_main_lifecycle_results(lifecycle_results, repository, config))
    return tuple(results)
