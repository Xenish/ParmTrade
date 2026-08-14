"""Independent LONG-entry lifecycle over the immutable candidate universe.

The legacy/base lifecycle remains the canonical market episode and therefore
continues to feed post-entry and reverse-short research.  This reducer consumes
the same observations but admits only observations whose LONG eligibility is
true.  It never mutates its input observations.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, MutableMapping, Sequence
from datetime import datetime, timezone
from typing import Any

from .canonical import CANDIDATE_OBSERVATION_VERSION
from .prod4 import (
    PROD_4_ENFORCEMENT_SWITCH_VERSION,
    PROD_4_FILTER_MANIFEST_HASH,
    PROD_4_FILTER_MANIFEST_VERSION,
)


LONG_LIFECYCLE_VERSION = "long-entry-lifecycle-v1.1.0"
LONG_ELIGIBILITY_VERSION = "long-entry-eligibility-v1.0.0"
LONG_LIVE_STORE_SCHEMA_VERSION = "long-entry-live-store-v1.0.0"


def long_live_store_identity(
    *, enforcement_enabled: bool = False,
) -> dict[str, Any]:
    """Return the strict identity shared by live LONG state/history stores."""

    return {
        "storeSchemaVersion": LONG_LIVE_STORE_SCHEMA_VERSION,
        "candidateObservationVersion": CANDIDATE_OBSERVATION_VERSION,
        "prod4ManifestVersion": PROD_4_FILTER_MANIFEST_VERSION,
        "prod4ManifestHash": PROD_4_FILTER_MANIFEST_HASH,
        "prod4EnforcementSwitchVersion": PROD_4_ENFORCEMENT_SWITCH_VERSION,
        "prod4EnforcementEnabled": enforcement_enabled is True,
        "longEligibilityVersion": LONG_ELIGIBILITY_VERSION,
        "longLifecycleVersion": LONG_LIFECYCLE_VERSION,
    }


def new_long_live_store(
    store_kind: str, *, enforcement_enabled: bool = False,
) -> dict[str, Any]:
    """Create an empty, fully identified live LONG store payload."""

    if store_kind not in {"STATE", "HISTORY"}:
        raise ValueError("store_kind must be STATE or HISTORY")
    payload: dict[str, Any] = {
        **long_live_store_identity(enforcement_enabled=enforcement_enabled),
        "storeKind": store_kind,
    }
    if store_kind == "STATE":
        payload["state"] = {}
    else:
        payload["signals"] = []
    return payload


def validate_long_live_store(
    payload: Mapping[str, Any], store_kind: str, *,
    enforcement_enabled: bool = False,
) -> None:
    """Reject missing/mixed live store identity before any mutation."""

    if not isinstance(payload, Mapping):
        raise ValueError(f"LONG {store_kind} store payload missing")
    if payload.get("storeKind") != store_kind:
        raise ValueError(
            f"LONG {store_kind} store identity mismatch: storeKind"
        )
    for field, expected in long_live_store_identity(
        enforcement_enabled=enforcement_enabled
    ).items():
        if field not in payload:
            raise ValueError(
                f"LONG {store_kind} store identity missing: {field}"
            )
        if payload.get(field) != expected:
            raise ValueError(
                f"LONG {store_kind} store identity mismatch: {field}"
            )
    collection_field = "state" if store_kind == "STATE" else "signals"
    collection = payload.get(collection_field)
    expected_type = MutableMapping if store_kind == "STATE" else list
    if not isinstance(collection, expected_type):
        raise ValueError(
            f"LONG {store_kind} store invalid: {collection_field}"
        )


def _iso_time(value: str | datetime) -> str:
    if isinstance(value, datetime):
        point = value
    else:
        point = datetime.fromisoformat(str(value))
    if point.tzinfo is None:
        point = point.replace(tzinfo=timezone.utc)
    return point.astimezone(timezone.utc).isoformat(timespec="seconds")


def _iso_time_ms(value: int) -> str:
    return datetime.fromtimestamp(
        value / 1000, timezone.utc
    ).isoformat(timespec="seconds")


def _required_observation_time_ms(candidate: Mapping[str, Any]) -> int:
    value = candidate.get("candidateObservationTimeMs")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(
            "LONG admission requires non-negative int "
            "candidateObservationTimeMs"
        )
    return value


def _market_episode_signal_time_ms(
    candidate: Mapping[str, Any],
) -> int | None:
    value = candidate.get("marketEpisodeSignalTimeMs")
    if value is None:
        # Direct reducer callers may not have passed through canonical rebinding
        # yet.  signalTimeMs is canonical telemetry only; it is never used as
        # the LONG admission/entry anchor.
        value = candidate.get("signalTimeMs")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _eligible(candidate: Mapping[str, Any]) -> bool:
    value = candidate.get("longEligibility")
    return isinstance(value, Mapping) and value.get("eligible") is True


def _rejection_reason(candidate: Mapping[str, Any]) -> str:
    eligibility = candidate.get("longEligibility")
    if not isinstance(eligibility, Mapping):
        return "LONG_ELIGIBILITY_CONTRACT_MISSING"
    reasons = eligibility.get("rejectionReasons")
    if isinstance(reasons, Sequence) and not isinstance(reasons, (str, bytes)):
        values = [str(item) for item in reasons if item]
        if values:
            return "+".join(values)
    return "LONG_ENTRY_INELIGIBLE"


def _effective_status(candidate: Mapping[str, Any]) -> str:
    policy = candidate.get("marketStructureRolePolicy")
    if isinstance(policy, Mapping):
        if str(policy.get("policyMode") or "OBSERVE").upper() == "OBSERVE":
            raw = candidate.get("rawSignalStatus", policy.get("rawSignalStatus"))
            if raw is not None:
                return str(raw)
        status = policy.get("effectiveSignalStatus")
        if isinstance(status, str) and status:
            return status
    status = candidate.get("signalStatus")
    return str(status) if status is not None else "WATCH"


def _close_active(
    state: MutableMapping[str, Any],
    history_by_id: MutableMapping[str, dict[str, Any]],
    *, symbol: str, now: str, event: str, reason: str,
) -> dict[str, Any] | None:
    active = state.pop(symbol, None)
    if not isinstance(active, Mapping):
        return None
    signal_id = active.get("longSignalId")
    record = history_by_id.get(str(signal_id))
    if record is None:
        return None
    record.update({
        "closedAt": now,
        "lifecycleStatus": "REJECTED" if event == "LONG_ELIGIBILITY_REJECTED" else "EXPIRED",
        "closedReason": reason,
    })
    record.setdefault("events", []).append({
        "event": event,
        "time": now,
        "status": active.get("effectiveSignalStatus"),
        "reason": reason,
    })
    return {
        "symbol": symbol,
        "longSignalId": signal_id,
        "event": event,
        "reason": reason,
    }


def apply_long_lifecycle_step(
    state: MutableMapping[str, Any],
    history: MutableMapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    effective_time: str | datetime,
    uncertain_symbols: set[str] | None = None,
    *,
    continuity_grace_steps: int = 1,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply one LONG-only step and return ``(long_results, events)``.

    An explicit eligibility rejection closes the LONG lifecycle immediately;
    grace applies only when a symbol is absent from the canonical observation
    stream.  The canonical market episode is never closed or modified here.
    """

    uncertain_symbols = set(uncertain_symbols or ())
    history.setdefault("longLifecycleVersion", LONG_LIFECYCLE_VERSION)
    history.setdefault("longEligibilityVersion", LONG_ELIGIBILITY_VERSION)
    records = history.setdefault("signals", [])
    history_by_id = {
        str(item.get("longSignalId")): item
        for item in records
        if isinstance(item, dict) and item.get("longSignalId") is not None
    }
    now = _iso_time(effective_time)
    seen: set[str] = set()
    output: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []

    for source in sorted(candidates, key=lambda item: str(item.get("symbol", ""))):
        candidate = copy.deepcopy(dict(source))
        symbol = str(candidate.get("symbol") or "")
        if not symbol:
            continue
        seen.add(symbol)
        if not _eligible(candidate):
            closed = _close_active(
                state, history_by_id, symbol=symbol, now=now,
                event="LONG_ELIGIBILITY_REJECTED",
                reason=_rejection_reason(candidate),
            )
            if closed is not None:
                events.append(closed)
            continue

        effective_status = _effective_status(candidate)
        previous = state.get(symbol)
        if not isinstance(previous, Mapping):
            admission_time_ms = _required_observation_time_ms(candidate)
            admission_time = _iso_time_ms(admission_time_ms)
            long_signal_id = f"LONG_ENTRY_V1:{symbol}:{admission_time_ms}"
            event = "NEW"
            event_time = admission_time
            record = {
                "longSignalId": long_signal_id,
                "longLifecycleVersion": LONG_LIFECYCLE_VERSION,
                "longEligibilityVersion": LONG_ELIGIBILITY_VERSION,
                "symbol": symbol,
                "marketEpisodeId": candidate.get("marketEpisodeId"),
                "marketEpisodeSignalTimeMs": _market_episode_signal_time_ms(
                    candidate
                ),
                "candidateObservationId": candidate.get("candidateObservationId"),
                "admissionTimeMs": admission_time_ms,
                "admittedAt": admission_time,
                "firstSeenAt": admission_time,
                "lastSeenAt": admission_time,
                "closedAt": None,
                "closedReason": None,
                "lifecycleStatus": "ACTIVE",
                "entryTimeMs": admission_time_ms,
                "entryPrice": candidate.get("analysisPrice", candidate.get("signalPrice")),
                "rawSignalStatusAtEntry": candidate.get(
                    "rawSignalStatus", candidate.get("signalStatus")
                ),
                "effectiveSignalStatusAtEntry": effective_status,
                "latestRawSignalStatus": candidate.get(
                    "rawSignalStatus", candidate.get("signalStatus")
                ),
                "latestEffectiveSignalStatus": effective_status,
                "initialSnapshot": copy.deepcopy(candidate),
                "events": [],
                "missingStepCount": 0,
            }
            records.append(record)
            history_by_id[long_signal_id] = record
        else:
            long_signal_id = str(previous["longSignalId"])
            record = history_by_id[long_signal_id]
            event_time = now
            previous_status = str(previous.get("effectiveSignalStatus") or "WATCH")
            if previous_status == "WATCH" and effective_status == "CONFIRMED":
                event = "UPGRADED"
            elif previous_status == "CONFIRMED" and effective_status == "WATCH":
                event = "DOWNGRADED"
            else:
                event = "UNCHANGED"
            record.update({
                "lastSeenAt": now,
                "latestRawSignalStatus": candidate.get(
                    "rawSignalStatus", candidate.get("signalStatus")
                ),
                "latestEffectiveSignalStatus": effective_status,
                "missingStepCount": 0,
            })
        record.setdefault("events", []).append({
            "event": event,
            "time": event_time,
            "rawStatus": candidate.get(
                "rawSignalStatus", candidate.get("signalStatus")
            ),
            "effectiveStatus": effective_status,
            "candidateObservationId": candidate.get("candidateObservationId"),
        })
        state[symbol] = {
            "longSignalId": long_signal_id,
            "effectiveSignalStatus": effective_status,
            "missingStepCount": 0,
        }
        candidate.update({
            "longSignalId": long_signal_id,
            "longSignalEvent": event,
            "rawSignalStatus": candidate.get(
                "rawSignalStatus", candidate.get("signalStatus")
            ),
            "effectiveSignalStatus": effective_status,
        })
        output.append(candidate)
        events.append({
            "symbol": symbol,
            "longSignalId": long_signal_id,
            "event": event,
        })

    for symbol in sorted(set(state) - seen):
        if symbol in uncertain_symbols:
            continue
        active = state[symbol]
        active["missingStepCount"] = int(active.get("missingStepCount") or 0) + 1
        record = history_by_id.get(str(active.get("longSignalId")))
        if record is not None:
            record["missingStepCount"] = active["missingStepCount"]
        if active["missingStepCount"] > continuity_grace_steps:
            closed = _close_active(
                state, history_by_id, symbol=symbol, now=now,
                event="EXPIRED", reason="CANONICAL_CANDIDATE_ABSENT",
            )
            if closed is not None:
                events.append(closed)

    return output, events


def rebuild_long_lifecycles(
    timeline: Sequence[MutableMapping[str, Any]],
    *,
    continuity_grace_steps: int = 1,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Rebuild additive LONG lifecycle fields for a historical timeline."""

    state: dict[str, Any] = {}
    history: dict[str, Any] = {
        "longLifecycleVersion": LONG_LIFECYCLE_VERSION,
        "longEligibilityVersion": LONG_ELIGIBILITY_VERSION,
        "signals": [],
    }
    for row in sorted(timeline, key=lambda item: str(item.get("effectiveTimeUtc", ""))):
        if row.get("status") != "COMPLETED":
            continue
        candidates = row.get("candidateObservations")
        if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
            candidates = row.get("lifecycleResults", row.get("matchedResults", []))
        long_results, events = apply_long_lifecycle_step(
            state,
            history,
            candidates,
            str(row["effectiveTimeUtc"]),
            set(row.get("uncertainSymbols") or ()),
            continuity_grace_steps=continuity_grace_steps,
        )
        row["longLifecycleResults"] = long_results
        row["longLifecycleEvents"] = events
    return state, history
