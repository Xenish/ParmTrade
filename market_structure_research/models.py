from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class StructureCoverageState(str, Enum):
    MAPPED_LOCAL = "MAPPED_LOCAL"
    NO_LOCAL_LEVEL_BUT_MACRO_EXISTS = "NO_LOCAL_LEVEL_BUT_MACRO_EXISTS"
    OLD_PRICE_COVERAGE_ONLY = "OLD_PRICE_COVERAGE_ONLY"
    NO_STRUCTURE_IN_SEARCHED_HISTORY = "NO_STRUCTURE_IN_SEARCHED_HISTORY"
    EDGE_OF_KNOWN_HISTORY = "EDGE_OF_KNOWN_HISTORY"
    TRUE_PRICE_DISCOVERY = "TRUE_PRICE_DISCOVERY"
    HISTORY_CENSORED = "HISTORY_CENSORED"
    LISTING_LIMITED = "LISTING_LIMITED"


class RoleLifecycleClass(str, Enum):
    FRESH_UNPROVEN = "FRESH_UNPROVEN"
    HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED = (
        "HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED"
    )
    HISTORICAL_LEVEL_NEW_ROLE_RETESTED = "HISTORICAL_LEVEL_NEW_ROLE_RETESTED"
    HISTORICAL_LEVEL_NEW_ROLE_CONFIRMED = "HISTORICAL_LEVEL_NEW_ROLE_CONFIRMED"
    ESTABLISHED_CURRENT_ROLE = "ESTABLISHED_CURRENT_ROLE"
    HEAVILY_CONTESTED = "HEAVILY_CONTESTED"
    FAILED_CURRENT_ROLE = "FAILED_CURRENT_ROLE"


class DirectionalConfidence(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    NONE = "NONE"


class RoleTransitionType(str, Enum):
    ORIGINAL_SUPPORT = "ORIGINAL_SUPPORT"
    ORIGINAL_RESISTANCE = "ORIGINAL_RESISTANCE"
    RESISTANCE_TO_SUPPORT = "RESISTANCE_TO_SUPPORT"
    SUPPORT_TO_RESISTANCE = "SUPPORT_TO_RESISTANCE"
    BROKEN_SUPPORT_TO_RECLAIMED_SUPPORT = "BROKEN_SUPPORT_TO_RECLAIMED_SUPPORT"
    BROKEN_RESISTANCE_TO_RECLAIMED_RESISTANCE = (
        "BROKEN_RESISTANCE_TO_RECLAIMED_RESISTANCE"
    )
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class TimeframeCoverage:
    history_requested_start_ms: int | None
    history_effective_requested_start_ms: int | None
    history_actual_start_ms: int | None
    history_coverage_end_ms: int | None
    history_expected_end_ms: int
    history_coverage_days: float
    history_coverage_bars: int
    requested_lookback_days: float
    listing_start_ms: int | None
    history_truncated_by_policy: bool
    history_truncated_by_listing: bool
    history_truncated_by_data: bool
    history_policy_boundary_applied: bool
    listing_boundary_applied: bool
    history_exhaustive_from_listing: bool
    requested_range_complete: bool
    future_leakage_detected: bool
    data_error_detected: bool
    interval_duration_error_count: int
    epoch_alignment_error_count: int
    missing_prefix_interval_count: int
    missing_internal_interval_count: int
    missing_suffix_interval_count: int
    missing_interval_count: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        return {
            "historyRequestedStartMs": value["history_requested_start_ms"],
            "historyEffectiveRequestedStartMs": value[
                "history_effective_requested_start_ms"
            ],
            "historyActualStartMs": value["history_actual_start_ms"],
            "historyCoverageEndMs": value["history_coverage_end_ms"],
            "historyExpectedEndMs": value["history_expected_end_ms"],
            "historyCoverageDays": value["history_coverage_days"],
            "historyCoverageBars": value["history_coverage_bars"],
            "requestedLookbackDays": value["requested_lookback_days"],
            "listingStartMs": value["listing_start_ms"],
            "historyTruncatedByPolicy": value["history_truncated_by_policy"],
            "historyTruncatedByListing": value["history_truncated_by_listing"],
            "historyTruncatedByData": value["history_truncated_by_data"],
            "historyPolicyBoundaryApplied": value[
                "history_policy_boundary_applied"
            ],
            "listingBoundaryApplied": value["listing_boundary_applied"],
            "historyExhaustiveFromListing": value["history_exhaustive_from_listing"],
            "requestedRangeComplete": value["requested_range_complete"],
            "futureLeakageDetected": value["future_leakage_detected"],
            "dataErrorDetected": value["data_error_detected"],
            "intervalDurationErrorCount": value[
                "interval_duration_error_count"
            ],
            "epochAlignmentErrorCount": value[
                "epoch_alignment_error_count"
            ],
            "missingPrefixIntervalCount": value[
                "missing_prefix_interval_count"
            ],
            "missingInternalIntervalCount": value[
                "missing_internal_interval_count"
            ],
            "missingSuffixIntervalCount": value[
                "missing_suffix_interval_count"
            ],
            "missingIntervalCount": value["missing_interval_count"],
            "status": value["status"],
        }


@dataclass(slots=True)
class MacroReference:
    reference_id: str
    zone_low: float
    zone_high: float
    center: float
    source_timeframe: str
    reference_role: str
    first_formed_at_ms: int
    last_interacted_at_ms: int | None
    age_days: float
    last_interaction_age_days: float | None
    macro_qualification_reasons: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "referenceId": self.reference_id,
            "zoneLow": self.zone_low,
            "zoneHigh": self.zone_high,
            "center": self.center,
            "sourceTimeframe": self.source_timeframe,
            "referenceRole": self.reference_role,
            "firstFormedAtMs": self.first_formed_at_ms,
            "lastInteractedAtMs": self.last_interacted_at_ms,
            "ageDays": self.age_days,
            "lastInteractionAgeDays": self.last_interaction_age_days,
            "macroQualificationReasons": list(self.macro_qualification_reasons),
            "evidence": dict(self.evidence),
            "actionable": False,
            "researchOnly": True,
        }
