from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any

from post_entry_research.target_aware_structure import build_target_aware_structure
from market_structure.role_lifecycle_kernel import (
    GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH,
    GEOMETRIC_SUPPORT_SELECTOR_VERSION,
    ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH,
    ROLE_EPISODE_ORIGIN_VERSION,
)

from .config import DEFAULT_RESEARCH_CONFIG, MarketStructureResearchConfig
from .coverage import (
    BUCKETS,
    DAY_MS,
    INTERVAL_MS,
    build_historical_price_coverage,
    build_history_coverage_context,
    build_observed_history_range,
)
from .macro import build_macro_structure_registry, build_macro_target_context
from .models import StructureCoverageState
from .role_lifecycle import build_role_lifecycle_context
from .semantic_manifest import (
    HISTORICAL_LEVEL_REGISTRY_SEMANTIC_MANIFEST_HASH,
    KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST_HASH,
    MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH,
)
from .version import (
    HISTORICAL_CONTEXT_VERSION,
    HISTORICAL_LEVEL_REGISTRY_VERSION,
    KERNEL_DIRECTIONAL_VERSION,
    MACRO_QUALIFICATION_VERSION,
    MACRO_STRUCTURE_MEMORY_VERSION,
    MARKET_STRUCTURE_RESEARCH_VERSION,
    ROLE_LIFECYCLE_VERSION,
)


def _recent_target_aware(
    shadow: Mapping[str, Any], *, entry_price: float,
) -> dict[str, Any] | None:
    if shadow.get("marketStructureStatus") != "AVAILABLE":
        return None
    try:
        return build_target_aware_structure(
            shadow, entry_price=entry_price, direction="LONG"
        )
    except (KeyError, TypeError, ValueError):
        return None


def _recent_tp3_obstruction_evidence(
    recent_shadow: Mapping[str, Any], *, entry_price: float,
) -> tuple[dict[str, Any] | None, int | None, bool]:
    """Read the legacy corridor with positive-only recovery on PARTIAL input.

    The shared target-aware contract correctly refuses PARTIAL snapshots because
    it promises complete corridor membership.  Research can still retain an
    obstruction that is literally present in that same immutable snapshot; it
    must never retain a zero from that recovery path.
    """

    target_aware = _recent_target_aware(
        recent_shadow, entry_price=entry_price,
    )
    recovered_from_partial = False
    if (
        target_aware is None
        and recent_shadow.get("marketStructureStatus") == "PARTIAL"
        and isinstance(recent_shadow.get("marketStructure"), Mapping)
    ):
        positive_only_shadow = dict(recent_shadow)
        positive_only_shadow["marketStructureStatus"] = "AVAILABLE"
        try:
            candidate = build_target_aware_structure(
                positive_only_shadow,
                entry_price=entry_price,
                direction="LONG",
            )
        except (KeyError, TypeError, ValueError):
            candidate = None
        candidate_count = (
            candidate.get("targets", {}).get("3pct", {}).get(
                "rawObstructionCount"
            )
            if isinstance(candidate, Mapping) else None
        )
        if (
            isinstance(candidate_count, int)
            and not isinstance(candidate_count, bool)
            and candidate_count > 0
        ):
            target_aware = dict(candidate)
            recovered_from_partial = True
    recent_tp3 = (
        None
        if target_aware is None
        else target_aware.get("targets", {}).get("3pct", {}).get(
            "rawObstructionCount"
        )
    )
    if not isinstance(recent_tp3, int) or isinstance(recent_tp3, bool):
        recent_tp3 = None
    return target_aware, recent_tp3, recovered_from_partial


def _recent_local_evidence(
    recent_shadow: Mapping[str, Any],
    *,
    recent_raw_obstruction_tp3: int | None,
    positive_only_from_partial: bool = False,
) -> dict[str, Any]:
    """Describe whether the legacy engine's local zero is interpretable.

    The separately acquired 30-day research series is not the input that
    produced ``rawObstructionCount``.  Therefore its coverage cannot prove (or
    disprove) the legacy engine's zero.  The AVAILABLE production contract and
    its own per-timeframe diagnostics are the authoritative evidence surface.
    """

    snapshot = recent_shadow.get("marketStructure")
    diagnostics = (
        snapshot.get("diagnostics", {}).get("timeframes", {})
        if isinstance(snapshot, Mapping) else {}
    )
    diagnostic_rows = [
        diagnostics.get(timeframe)
        for timeframe in ("15m", "1h")
        if isinstance(diagnostics.get(timeframe), Mapping)
    ]
    diagnostics_available = len(diagnostic_rows) == 2
    diagnostics_complete = bool(
        diagnostics_available
        and all(
            row.get("historyRequirementMet") is True
            and row.get("isContiguous") is True
            and row.get("isEpochAligned") is True
            for row in diagnostic_rows
        )
    )
    production_payload_available = bool(
        recent_shadow.get("marketStructureStatus") in {"AVAILABLE", "PARTIAL"}
        and isinstance(snapshot, Mapping)
    )
    production_contract_available = bool(
        recent_shadow.get("marketStructureStatus") == "AVAILABLE"
        and isinstance(snapshot, Mapping)
    )
    raw_value_available = bool(
        production_payload_available
        and recent_raw_obstruction_tp3 is not None
    )
    positive_observed = bool(
        raw_value_available and recent_raw_obstruction_tp3 > 0
    )
    # A positive hit survives incomplete history, but a zero is an absence
    # claim and therefore needs both legacy input timeframes to be proven
    # complete.  Missing diagnostics are never treated as implicit coverage.
    absence_interpretable = bool(
        production_contract_available
        and raw_value_available
        and diagnostics_complete
        and not positive_only_from_partial
    )
    return {
        "status": (
            "POSITIVE_OBSERVED"
            if positive_observed else (
                "ZERO_OBSERVED_COMPLETE_ENGINE_INPUT"
                if absence_interpretable else "UNKNOWN_ENGINE_INPUT_INCOMPLETE"
            )
        ),
        "positiveEvidenceObserved": positive_observed,
        "positiveEvidenceUsable": positive_observed,
        "positiveOnlyFromPartialEngineInput": positive_only_from_partial,
        "rawValueAvailable": raw_value_available,
        "absenceInterpretable": absence_interpretable,
        "productionPayloadAvailable": production_payload_available,
        "productionContractAvailable": production_contract_available,
        "engineDiagnosticsAvailable": diagnostics_available,
        "engineDiagnosticsComplete": (
            diagnostics_complete if diagnostics_available else None
        ),
        "basis": (
            "LEGACY_ENGINE_PARTIAL_INPUT_POSITIVE_ONLY"
            if positive_only_from_partial
            else "LEGACY_ENGINE_INPUT_NOT_RESEARCH_30D_ACQUISITION"
        ),
    }


def _causal_acquisition_view(
    acquisition_by_timeframe: Mapping[str, Mapping[str, Any]] | None,
    causal: Mapping[str, Sequence[Any]],
    *,
    analysis_time_ms: int,
) -> dict[str, dict[str, Any]]:
    """Separate the fetched/cache range from the lifecycle-consumed slice."""

    result: dict[str, dict[str, Any]] = {}
    for timeframe, source in dict(acquisition_by_timeframe or {}).items():
        if not isinstance(source, Mapping):
            continue
        row = copy.deepcopy(dict(source))
        candles = tuple(causal.get(str(timeframe), ()))
        slice_start = candles[0].open_time_ms if candles else None
        slice_end = candles[-1].close_time_ms + 1 if candles else None
        requested_end = row.get("requestedEndMs")
        actual_end = row.get("actualEndMs")
        contains_post_analysis = bool(
            (
                isinstance(requested_end, int)
                and not isinstance(requested_end, bool)
                and requested_end > analysis_time_ms
            )
            or (
                isinstance(actual_end, int)
                and not isinstance(actual_end, bool)
                and actual_end > analysis_time_ms
            )
        )
        row.update({
            "acquisitionScope": (
                "RUN_CACHE_RANGE"
                if contains_post_analysis else "LIFECYCLE_REQUEST_RANGE"
            ),
            "causalSliceApplied": True,
            "causalSliceAnalysisTimeMs": analysis_time_ms,
            "causalSliceActualStartMs": slice_start,
            "causalSliceActualEndMs": slice_end,
            "causalSliceBarCount": len(candles),
            "acquiredRangeContainsPostAnalysisData": contains_post_analysis,
            "postAnalysisDataConsumed": False,
        })
        result[str(timeframe)] = row
    return result


def _observed_history_candles(
    causal: Mapping[str, Sequence[Any]],
    *,
    known_before_ms: int,
) -> tuple[tuple[Any, ...], str | None, int | None, bool]:
    """Stitch the oldest series to the signal boundary without overlap.

    A 4h/1h candle containing the signal candle is unknowable at signal open.
    Completed finer candles fill that tail in order: 4h -> 1h -> 15m.
    """

    non_empty = [
        (timeframe, tuple(causal.get(timeframe, ())))
        for timeframe in ("1h", "4h", "15m")
        if causal.get(timeframe)
    ]
    if not non_empty:
        return (), None, None, False
    interval_ms_by_timeframe = {
        "15m": 15 * 60_000,
        "1h": 60 * 60_000,
        "4h": 4 * 60 * 60_000,
    }
    finer_by_base = {
        "4h": ("1h", "15m"),
        "1h": ("15m",),
        "15m": (),
    }

    def stitched_candidate(
        base_timeframe: str, base: Sequence[Any],
    ) -> tuple[tuple[Any, ...], str, int, bool]:
        selected = [
            item for item in base
            if item.close_time_ms + 1 <= known_before_ms
        ]
        contiguous = bool(selected) and all(
            current.open_time_ms - previous.open_time_ms
            == interval_ms_by_timeframe[base_timeframe]
            for previous, current in zip(selected, selected[1:])
        )
        cursor_end_ms = (
            selected[-1].close_time_ms + 1
            if selected else base[0].open_time_ms
        )
        source_parts = [base_timeframe]
        for timeframe in finer_by_base[base_timeframe]:
            tail = [
                item for item in causal.get(timeframe, ())
                if item.open_time_ms >= cursor_end_ms
                and item.close_time_ms + 1 <= known_before_ms
            ]
            if not tail:
                continue
            contiguous = bool(
                contiguous
                and tail[0].open_time_ms == cursor_end_ms
                and all(
                    current.open_time_ms - previous.open_time_ms
                    == interval_ms_by_timeframe[timeframe]
                    for previous, current in zip(tail, tail[1:])
                )
            )
            selected.extend(tail)
            cursor_end_ms = tail[-1].close_time_ms + 1
            source_parts.append(f"{timeframe}_TAIL")
        return (
            tuple(selected),
            "_WITH_".join(source_parts),
            cursor_end_ms,
            bool(contiguous and cursor_end_ms == known_before_ms),
        )

    candidates = [
        stitched_candidate(timeframe, values)
        for timeframe, values in non_empty
    ]
    timeframe_priority = {"4h": 0, "1h": 1, "15m": 2}
    return min(
        candidates,
        key=lambda item: (
            (
                item[0][0].open_time_ms
                if item[0] else item[2]
            ),
            0 if item[3] else 1,
            timeframe_priority[item[1].split("_WITH_", 1)[0]],
        ),
    )


def _historical_bucket_grid_coverage(
    candles_1h: Sequence[Any],
    *,
    analysis_time_ms: int,
    known_before_ms: int,
    listing_start_ms: int | None,
    coverage_1h: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """Prove completeness on each age bucket's own expected 1h grid.

    Whole-range coverage is too coarse for the historical-price buckets.  A
    missing 120d prefix does not censor RECENT, while a complete recent suffix
    does not prove OLDER_90_180.  Known listing time is the only boundary that
    can make pre-listing intervals naturally absent; a policy/data boundary
    remains missing evidence.
    """

    interval_ms = INTERVAL_MS["1h"]
    expected_end_ms = known_before_ms - known_before_ms % interval_ms
    aligned_listing_start_ms = (
        None
        if listing_start_ms is None
        else int(listing_start_ms) // interval_ms * interval_ms
    )
    data_clean = bool(
        coverage_1h.get("dataErrorDetected") is False
        and coverage_1h.get("futureLeakageDetected") is False
    )
    actual_opens = {
        int(item.open_time_ms)
        for item in candles_1h
        if item.close_time_ms + 1 <= known_before_ms
    }
    # Include one extra hour before the oldest close-time boundary, then use
    # the exact same age predicate as historical price coverage.
    scan_start_ms = (
        analysis_time_ms - max(end for _, _, end in BUCKETS) * DAY_MS
        - interval_ms
    )
    scan_start_ms -= scan_start_ms % interval_ms
    result: dict[str, dict[str, Any]] = {}
    for label, minimum_age_days, maximum_age_days in BUCKETS:
        expected_opens = {
            open_time_ms
            for open_time_ms in range(
                scan_start_ms, expected_end_ms, interval_ms
            )
            if (
                aligned_listing_start_ms is None
                or open_time_ms >= aligned_listing_start_ms
            )
            and minimum_age_days
            <= (
                analysis_time_ms - (open_time_ms + interval_ms)
            ) / DAY_MS
            < maximum_age_days
        }
        observed_opens = {
            open_time_ms
            for open_time_ms in actual_opens
            if minimum_age_days
            <= (
                analysis_time_ms - (open_time_ms + interval_ms)
            ) / DAY_MS
            < maximum_age_days
        }
        missing_opens = expected_opens - observed_opens
        unexpected_opens = observed_opens - expected_opens
        range_complete = bool(
            data_clean and not missing_opens and not unexpected_opens
        )
        result[label] = {
            "expectedBarCount": len(expected_opens),
            "searchedBarCountObserved": len(observed_opens),
            "missingIntervalCount": len(missing_opens),
            "unexpectedIntervalCount": len(unexpected_opens),
            "searchedRangeComplete": range_complete,
            "absenceInterpretable": range_complete,
            "countComplete": range_complete,
            "listingBoundaryApplied": aligned_listing_start_ms is not None,
            "knownBeforeMs": known_before_ms,
        }
    return result


def _classification(
    *,
    coverage_context: Mapping[str, Any],
    observed: Mapping[str, Any],
    historical_price_coverage: Mapping[str, Any],
    macro_target_context: Mapping[str, Any],
    recent_raw_obstruction_tp3: int | None,
    historical_min_coverage_days: int,
    recent_local_evidence_interpretable: bool | None = None,
) -> tuple[str | None, list[str], dict[str, Any]]:
    if not coverage_context.get("classificationUsable"):
        return None, ["CLASSIFICATION_DISABLED_BY_COVERAGE_ERROR"], {
            "classificationUsable": False,
            "futureLeakageDetected": bool(
                coverage_context.get("futureLeakageDetected")
            ),
        }
    tp3_macro = macro_target_context.get("targets", {}).get("tp3", {})
    tp3_coverage = historical_price_coverage.get("targets", {}).get("tp3", {})
    macro_reference_exists = bool(
        tp3_macro.get("qualifiedMacroReferenceExists")
        or tp3_macro.get("macroReferenceExists")
    )
    macro_resistance_exists = bool(
        tp3_macro.get("qualifiedMacroResistanceExists")
        or tp3_macro.get("macroResistanceCount")
    )
    older_coverage = bool(tp3_coverage.get("hasOlderPriceCoverage"))
    exhaustive = bool(coverage_context.get("historyExhaustiveFromListing"))
    coverage_15m = coverage_context.get("coverage15m", {})
    coverage_1h = coverage_context.get("coverage1h", {})
    coverage_4h = coverage_context.get("coverage4h", {})
    research_15m_range_complete = bool(
        coverage_15m.get("requestedRangeComplete")
    )
    recent_local_evidence_interpretable = bool(
        (
            isinstance(recent_raw_obstruction_tp3, int)
            and not isinstance(recent_raw_obstruction_tp3, bool)
        )
        if recent_local_evidence_interpretable is None
        else recent_local_evidence_interpretable
    )
    max_days = max(
        float(coverage_1h.get("historyCoverageDays") or 0.0),
        float(coverage_4h.get("historyCoverageDays") or 0.0),
    )
    requested_1h_days = float(
        coverage_1h.get("requestedLookbackDays") or 0.0
    )
    extended_ranges_complete = bool(
        coverage_1h.get("requestedRangeComplete")
        and coverage_4h.get("requestedRangeComplete")
    )
    searched_history_sufficient = bool(
        extended_ranges_complete
        and (
            requested_1h_days >= historical_min_coverage_days
            or max_days >= historical_min_coverage_days
        )
    )
    listing_start_ms = coverage_context.get("listingStartMs")
    coverage_end_candidates = [
        value for value in (
            coverage_1h.get("historyExpectedEndMs"),
            coverage_4h.get("historyExpectedEndMs"),
        )
        if isinstance(value, int) and not isinstance(value, bool)
    ]
    listing_age_days = (
        None
        if not isinstance(listing_start_ms, int) or isinstance(listing_start_ms, bool)
        or not coverage_end_candidates
        else max(0.0, (max(coverage_end_candidates) - listing_start_ms) / DAY_MS)
    )
    listing_limited = bool(
        exhaustive
        and extended_ranges_complete
        and listing_age_days is not None
        and listing_age_days < historical_min_coverage_days
    )
    observed_high = observed.get("observedHistoryHighBeforeSignal")
    entry = observed.get("entryAboveObservedHigh")
    tp3_above = observed.get("tp3AboveObservedHigh")
    observed_complete_to_signal = bool(
        observed.get("observedHistoryCompleteThroughSignalStart")
    )
    evidence = {
        "classificationUsable": True,
        "recentRawObstructionCountToTP3": recent_raw_obstruction_tp3,
        "qualifiedMacroReferenceExistsToTP3": macro_reference_exists,
        "qualifiedMacroResistanceExistsToTP3": macro_resistance_exists,
        "olderPriceCoverageExistsToTP3": older_coverage,
        "historyExhaustiveFromListing": exhaustive,
        "recentLocalEvidenceInterpretable": (
            recent_local_evidence_interpretable
        ),
        "recentLocalAbsenceInterpretable": (
            recent_local_evidence_interpretable
        ),
        # Compatibility alias. Its semantics are explicitly the engine input,
        # not the independently acquired 30-day research range.
        "recentRequestedRangeComplete": recent_local_evidence_interpretable,
        "recentResearch30dRequestedRangeComplete": (
            research_15m_range_complete
        ),
        "extendedRequestedRangesComplete": extended_ranges_complete,
        "searchedHistorySufficient": searched_history_sufficient,
        "listingAgeDays": listing_age_days,
        "listingLimited": listing_limited,
        "observedHistoryHighBeforeSignal": observed_high,
        "entryAboveObservedHigh": entry,
        "tp3AboveObservedHigh": tp3_above,
        "observedHistoryCompleteThroughSignalStart": (
            observed_complete_to_signal
        ),
        "olderPriceCoverageAbsenceInterpretable": bool(
            tp3_coverage.get("absenceInterpretable")
        ),
        "macroResistanceAbsenceInterpretable": bool(
            tp3_macro.get("macroResistanceAbsenceInterpretable")
        ),
        "macroReferenceAbsenceInterpretable": bool(
            tp3_macro.get("macroReferenceAbsenceInterpretable")
        ),
        "acquisitionErrorsByTimeframe": copy.deepcopy(dict(
            coverage_context.get("acquisitionErrorsByTimeframe") or {}
        )),
    }

    if recent_raw_obstruction_tp3 is not None and recent_raw_obstruction_tp3 > 0:
        return StructureCoverageState.MAPPED_LOCAL.value, [
            "RECENT_TP3_OBSTRUCTION_PRESENT"
        ], evidence
    if (
        recent_raw_obstruction_tp3 is None
        and listing_limited
        and observed_high is None
    ):
        return StructureCoverageState.LISTING_LIMITED.value, [
            "EXHAUSTIVE_FROM_LISTING",
            "LISTING_HISTORY_SHORTER_THAN_RESEARCH_MINIMUM",
            "RECENT_TP3_OBSTRUCTION_NATURALLY_UNAVAILABLE",
            "NO_COMPLETED_PRE_SIGNAL_HISTORY_NATURALLY_AVAILABLE",
        ], evidence
    if not recent_local_evidence_interpretable:
        return StructureCoverageState.HISTORY_CENSORED.value, [
            "RECENT_LEGACY_ENGINE_INPUT_NOT_INTERPRETABLE",
            "NO_LOCAL_RESISTANCE_CANNOT_BE_PROVEN",
        ], evidence
    if recent_raw_obstruction_tp3 is None:
        return StructureCoverageState.HISTORY_CENSORED.value, [
            "RECENT_TP3_OBSTRUCTION_UNAVAILABLE",
            "NO_LOCAL_RESISTANCE_CANNOT_BE_PROVEN",
        ], evidence
    if macro_reference_exists:
        return StructureCoverageState.NO_LOCAL_LEVEL_BUT_MACRO_EXISTS.value, [
            "RECENT_TP3_OBSTRUCTION_ZERO",
            "QUALIFIED_MACRO_REFERENCE_TO_TP3",
            *(
                ["QUALIFIED_MACRO_RESISTANCE_TO_TP3"]
                if macro_resistance_exists else []
            ),
        ], evidence
    if listing_limited and observed_high is None:
        return StructureCoverageState.LISTING_LIMITED.value, [
            "EXHAUSTIVE_FROM_LISTING",
            "LISTING_HISTORY_SHORTER_THAN_RESEARCH_MINIMUM",
            "NO_COMPLETED_PRE_SIGNAL_HISTORY_NATURALLY_AVAILABLE",
        ], evidence
    if not observed_complete_to_signal:
        return StructureCoverageState.HISTORY_CENSORED.value, [
            "OBSERVED_HISTORY_NOT_COMPLETE_THROUGH_SIGNAL_START",
            "EDGE_AND_PRICE_DISCOVERY_CANNOT_BE_PROVEN",
        ], evidence
    if observed_high is None:
        return StructureCoverageState.HISTORY_CENSORED.value, [
            "OBSERVED_HISTORY_RANGE_UNAVAILABLE",
            "NO_LOCAL_RESISTANCE_IS_NOT_CLEAR_UPSIDE",
        ], evidence
    if not extended_ranges_complete:
        return StructureCoverageState.HISTORY_CENSORED.value, [
            "EXTENDED_REQUESTED_RANGE_INCOMPLETE",
            "NO_LOCAL_RESISTANCE_IS_NOT_CLEAR_UPSIDE",
        ], evidence
    if (
        (exhaustive or searched_history_sufficient)
        and observed_high is not None
        and entry is False
        and tp3_above is True
    ):
        return StructureCoverageState.EDGE_OF_KNOWN_HISTORY.value, [
            "ENTRY_WITHIN_OBSERVED_RANGE",
            "TP3_ABOVE_OBSERVED_RANGE",
        ], evidence
    if exhaustive and entry is True:
        return StructureCoverageState.TRUE_PRICE_DISCOVERY.value, [
            "EXHAUSTIVE_FROM_LISTING",
            "ENTRY_ABOVE_OBSERVED_HISTORY_HIGH",
        ], evidence
    if listing_limited:
        return StructureCoverageState.LISTING_LIMITED.value, [
            "EXHAUSTIVE_FROM_LISTING",
            "LISTING_HISTORY_SHORTER_THAN_RESEARCH_MINIMUM",
            "NO_EDGE_OR_PRICE_DISCOVERY_CONDITION",
        ], evidence
    if not searched_history_sufficient:
        return StructureCoverageState.HISTORY_CENSORED.value, [
            "SEARCHED_HISTORY_SHORTER_THAN_RESEARCH_MINIMUM",
            "NO_LOCAL_RESISTANCE_IS_NOT_CLEAR_UPSIDE",
        ], evidence
    if older_coverage:
        return StructureCoverageState.OLD_PRICE_COVERAGE_ONLY.value, [
            "RECENT_TP3_OBSTRUCTION_ZERO",
            "OLDER_PRICE_COVERAGE_TO_TP3",
            "NO_QUALIFIED_MACRO_REFERENCE_TO_TP3",
        ], evidence
    return StructureCoverageState.NO_STRUCTURE_IN_SEARCHED_HISTORY.value, [
        "RECENT_TP3_OBSTRUCTION_ZERO",
        "NO_QUALIFIED_MACRO_REFERENCE_TO_TP3",
        "NO_OLDER_PRICE_COVERAGE_TO_TP3",
        "SEARCHED_HISTORY_SUFFICIENT",
    ], evidence


def _frozen_hypothesis_eligibility(
    *,
    state: str | None,
    classification_evidence: Mapping[str, Any],
    role_context: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Materialize frozen cohorts without turning unknown evidence into false."""

    def result(
        status: str, definition: str, reasons: Sequence[str],
    ) -> dict[str, Any]:
        return {
            "evaluationStatus": status,
            "eligible": True if status == "ELIGIBLE" else (
                False if status == "NOT_ELIGIBLE" else None
            ),
            "cohortDefinition": definition,
            "reasonCodes": list(reasons),
        }

    hypotheses: dict[str, dict[str, Any]] = {}
    usable = bool(classification_evidence.get("classificationUsable"))
    recent = classification_evidence.get("recentRawObstructionCountToTP3")
    recent_value_available = bool(
        usable and isinstance(recent, int) and not isinstance(recent, bool)
    )
    recent_positive = bool(recent_value_available and recent > 0)
    recent_absence_interpretable = bool(
        classification_evidence.get(
            "recentLocalAbsenceInterpretable",
            classification_evidence.get(
                "recentLocalEvidenceInterpretable",
                classification_evidence.get("recentRequestedRangeComplete"),
            ),
        )
    )
    # Positive observations are usable on a partial prefix.  A zero becomes an
    # evaluable absence only when the engine input itself is complete.
    recent_available = bool(
        recent_positive
        or (
            recent_value_available
            and recent == 0
            and recent_absence_interpretable
        )
    )
    recent_zero = recent_available and recent == 0
    macro_reference = bool(
        classification_evidence.get("qualifiedMacroReferenceExistsToTP3")
    )
    macro_resistance = bool(
        classification_evidence.get("qualifiedMacroResistanceExistsToTP3")
    )
    older_coverage = bool(
        classification_evidence.get("olderPriceCoverageExistsToTP3")
    )
    macro_reference_absence_known = bool(
        classification_evidence.get("macroReferenceAbsenceInterpretable")
    )
    macro_resistance_absence_known = bool(
        classification_evidence.get("macroResistanceAbsenceInterpretable")
    )
    older_absence_known = bool(
        classification_evidence.get("olderPriceCoverageAbsenceInterpretable")
    )

    h_ms1_definition = "recentRawObstructionToTP3 == 0"
    if not recent_available:
        hypotheses["H-MS1"] = result(
            "UNAVAILABLE", h_ms1_definition,
            ["RECENT_TP3_EVIDENCE_NOT_INTERPRETABLE"],
        )
    else:
        hypotheses["H-MS1"] = result(
            "ELIGIBLE" if recent_zero else "NOT_ELIGIBLE",
            h_ms1_definition,
            ["RECENT_TP3_OBSTRUCTION_ZERO" if recent_zero else "RECENT_TP3_OBSTRUCTION_PRESENT"],
        )

    h_ms2_definition = (
        "recentRawObstructionToTP3 == 0 AND "
        "qualifiedMacroResistanceExistsToTP3 == true"
    )
    if not recent_available:
        hypotheses["H-MS2"] = result(
            "UNAVAILABLE", h_ms2_definition,
            ["RECENT_TP3_EVIDENCE_NOT_INTERPRETABLE"],
        )
    elif not recent_zero:
        hypotheses["H-MS2"] = result(
            "NOT_ELIGIBLE", h_ms2_definition,
            ["RECENT_TP3_OBSTRUCTION_PRESENT"],
        )
    elif macro_resistance:
        hypotheses["H-MS2"] = result(
            "ELIGIBLE", h_ms2_definition,
            ["QUALIFIED_MACRO_RESISTANCE_TO_TP3"],
        )
    elif macro_resistance_absence_known:
        hypotheses["H-MS2"] = result(
            "NOT_ELIGIBLE", h_ms2_definition,
            ["NO_QUALIFIED_MACRO_RESISTANCE_TO_TP3"],
        )
    else:
        hypotheses["H-MS2"] = result(
            "UNAVAILABLE", h_ms2_definition,
            ["MACRO_RESISTANCE_ABSENCE_NOT_INTERPRETABLE"],
        )

    h_ms3_definition = (
        "recentRawObstructionToTP3 == 0 AND olderPriceCoverageToTP3 == true "
        "AND qualifiedMacroResistanceExistsToTP3 == false"
    )
    if not recent_available:
        h_ms3 = result(
            "UNAVAILABLE", h_ms3_definition,
            ["RECENT_TP3_EVIDENCE_NOT_INTERPRETABLE"],
        )
    elif not recent_zero:
        h_ms3 = result(
            "NOT_ELIGIBLE", h_ms3_definition,
            ["RECENT_TP3_OBSTRUCTION_PRESENT"],
        )
    elif not older_coverage and not older_absence_known:
        h_ms3 = result(
            "UNAVAILABLE", h_ms3_definition,
            ["OLDER_PRICE_COVERAGE_ABSENCE_NOT_INTERPRETABLE"],
        )
    elif not older_coverage:
        h_ms3 = result(
            "NOT_ELIGIBLE", h_ms3_definition,
            ["NO_OLDER_PRICE_COVERAGE_TO_TP3"],
        )
    elif macro_resistance:
        h_ms3 = result(
            "NOT_ELIGIBLE", h_ms3_definition,
            ["QUALIFIED_MACRO_RESISTANCE_TO_TP3"],
        )
    elif not macro_resistance_absence_known:
        h_ms3 = result(
            "UNAVAILABLE", h_ms3_definition,
            ["MACRO_RESISTANCE_ABSENCE_NOT_INTERPRETABLE"],
        )
    else:
        h_ms3 = result(
            "ELIGIBLE", h_ms3_definition,
            ["OLDER_PRICE_COVERAGE_WITHOUT_MACRO_RESISTANCE"],
        )
    hypotheses["H-MS3"] = h_ms3

    h_ms4_definition = (
        "recentRawObstructionToTP3 == 0 AND macroReferenceToTP3 == 0 "
        "AND searchedHistorySufficient == true"
    )
    if not recent_available:
        h_ms4 = result(
            "UNAVAILABLE", h_ms4_definition,
            ["RECENT_TP3_EVIDENCE_NOT_INTERPRETABLE"],
        )
    elif not recent_zero:
        h_ms4 = result(
            "NOT_ELIGIBLE", h_ms4_definition,
            ["RECENT_TP3_OBSTRUCTION_PRESENT"],
        )
    elif macro_reference:
        h_ms4 = result(
            "NOT_ELIGIBLE", h_ms4_definition,
            ["QUALIFIED_MACRO_REFERENCE_TO_TP3"],
        )
    elif not macro_reference_absence_known:
        h_ms4 = result(
            "UNAVAILABLE", h_ms4_definition,
            ["MACRO_REFERENCE_ABSENCE_NOT_INTERPRETABLE"],
        )
    elif classification_evidence.get("searchedHistorySufficient"):
        h_ms4 = result(
            "ELIGIBLE", h_ms4_definition,
            ["NO_MACRO_REFERENCE_IN_SUFFICIENTLY_SEARCHED_HISTORY"],
        )
    else:
        h_ms4 = result(
            "NOT_ELIGIBLE", h_ms4_definition,
            ["SEARCHED_HISTORY_NOT_SUFFICIENT"],
        )
    hypotheses["H-MS4"] = h_ms4

    state_available = state not in {
        None,
        StructureCoverageState.HISTORY_CENSORED.value,
        StructureCoverageState.LISTING_LIMITED.value,
    }
    for hypothesis_id, expected_state in (
        ("H-MS5-EDGE", StructureCoverageState.EDGE_OF_KNOWN_HISTORY.value),
        ("H-MS5-PRICE_DISCOVERY", StructureCoverageState.TRUE_PRICE_DISCOVERY.value),
    ):
        definition = f"structureCoverageState == {expected_state}"
        hypotheses[hypothesis_id] = result(
            (
                "UNAVAILABLE" if not state_available else (
                    "ELIGIBLE" if state == expected_state else "NOT_ELIGIBLE"
                )
            ),
            definition,
            [
                "STRUCTURE_COVERAGE_STATE_UNAVAILABLE"
                if not state_available else f"STRUCTURE_COVERAGE_STATE_{state}"
            ],
        )

    role_context_available = isinstance(role_context, Mapping)
    nearest_support = (
        role_context.get("nearestGeometricSupport")
        if role_context_available else None
    )
    role_class = (
        nearest_support.get("roleLifecycleClass")
        if isinstance(nearest_support, Mapping) else None
    )
    for hypothesis_id, expected_class in (
        ("H-R1", "FRESH_UNPROVEN"),
        ("H-R2", "HISTORICAL_LEVEL_NEW_ROLE_UNCONFIRMED"),
        ("H-R3", "HISTORICAL_LEVEL_NEW_ROLE_RETESTED"),
        ("H-R4", "HISTORICAL_LEVEL_NEW_ROLE_CONFIRMED"),
    ):
        hypotheses[hypothesis_id] = result(
            (
                "UNAVAILABLE" if not role_context_available else (
                    "ELIGIBLE" if role_class == expected_class else "NOT_ELIGIBLE"
                )
            ),
            f"nearestGeometricSupport.roleLifecycleClass == {expected_class}",
            [
                "ROLE_LIFECYCLE_CONTEXT_UNAVAILABLE"
                if not role_context_available else (
                    "NO_NEAREST_GEOMETRIC_SUPPORT"
                    if role_class is None else f"ROLE_LIFECYCLE_CLASS_{role_class}"
                )
            ],
        )

    if not isinstance(role_context, Mapping):
        hypotheses["H-R5"] = result(
            "UNAVAILABLE",
            "legacy-suppressed HIGH/KEY historical RESISTANCE_TO_SUPPORT",
            ["ROLE_LIFECYCLE_CONTEXT_UNAVAILABLE"],
        )
    else:
        h_r5_matches = [
            item for item in role_context.get("suppressedSupports", [])
            if isinstance(item, Mapping)
            and item.get("historicalImportance") in {"HIGH", "KEY_LEVEL"}
            and item.get("roleTransitionType") == "RESISTANCE_TO_SUPPORT"
            and item.get("historicalInteractionBeforeCurrentRole") is True
        ]
        hypotheses["H-R5"] = result(
            "ELIGIBLE" if h_r5_matches else "NOT_ELIGIBLE",
            "legacy-suppressed HIGH/KEY historical RESISTANCE_TO_SUPPORT",
            [
                "SUPPRESSED_HISTORICAL_R_TO_S_SUPPORT_PRESENT"
                if h_r5_matches else "NO_MATCHING_SUPPRESSED_SUPPORT"
            ],
        )
        hypotheses["H-R5"]["matchingLevelCount"] = len(h_r5_matches)

    return {
        "schemaVersion": "market-structure-frozen-hypothesis-eligibility-v1",
        "unknownIsFalse": False,
        "hypotheses": hypotheses,
    }


def build_market_structure_research_context(
    *,
    recent_shadow: Mapping[str, Any],
    native_recent_snapshot: Mapping[str, Any],
    candles_15m: Sequence[Any],
    candles_1h: Sequence[Any],
    candles_4h: Sequence[Any] = (),
    macro_candles_1h: Sequence[Any] | None = None,
    analysis_time_ms: int,
    entry_price: float,
    listing_start_ms: int | None = None,
    requested_start_ms_by_timeframe: Mapping[str, int | None] | None = None,
    acquisition_start_ms_by_timeframe: Mapping[str, int | None] | None = None,
    acquisition_by_timeframe: Mapping[str, Mapping[str, Any]] | None = None,
    acquisition_errors_by_timeframe: Mapping[str, str] | None = None,
    zone_timestamps_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    shared_role_lifecycle_kernel_result: Mapping[str, Any] | None = None,
    historical_level_registry_context: Mapping[str, Any] | None = None,
    config: MarketStructureResearchConfig = DEFAULT_RESEARCH_CONFIG,
) -> dict[str, Any] | None:
    """Build additive research telemetry without mutating any input snapshot."""

    if not config.any_enabled:
        return None
    if analysis_time_ms <= 0 or entry_price <= 0:
        raise ValueError("Research analysis_time_ms/entry_price pozitif olmalıdır.")
    extended_1h = list(macro_candles_1h if macro_candles_1h is not None else candles_1h)
    # These are per-lifecycle search-policy boundaries. Cache acquisition
    # boundaries are intentionally separate and may be much older.
    request_starts = dict(requested_start_ms_by_timeframe or {})
    request_starts.setdefault(
        "15m", analysis_time_ms - config.recent_structure_lookback_days * DAY_MS
    )
    request_starts.setdefault(
        "1h", analysis_time_ms - config.macro_1h_max_lookback_days * DAY_MS
    )
    request_starts.setdefault(
        "4h",
        listing_start_ms
        if listing_start_ms is not None
        else (
            acquisition_start_ms_by_timeframe or {}
        ).get("4h", 0),
    )
    coverage_context, causal = build_history_coverage_context(
        candles_by_timeframe={
            "15m": list(candles_15m),
            "1h": extended_1h,
            "4h": list(candles_4h),
        },
        analysis_time_ms=analysis_time_ms,
        requested_start_ms_by_timeframe=request_starts,
        listing_start_ms=listing_start_ms,
    )
    causal_acquisition = _causal_acquisition_view(
        acquisition_by_timeframe,
        causal,
        analysis_time_ms=analysis_time_ms,
    )
    coverage_context["acquisitionStartMsByTimeframe"] = dict(
        acquisition_start_ms_by_timeframe or {}
    )
    coverage_context["acquisitionByTimeframe"] = copy.deepcopy(
        causal_acquisition
    )
    coverage_context["acquisitionErrorsByTimeframe"] = dict(
        acquisition_errors_by_timeframe or {}
    )

    history_enabled = config.historical_structure_context_enabled
    coverage_required = bool(
        history_enabled or config.macro_structure_memory_enabled
    )
    historical_registry = copy.deepcopy(
        dict(historical_level_registry_context or {})
    )
    historical_registry_error = (
        config.historical_level_registry_enabled
        and historical_registry.get("status") == "ERROR_NATIVE_FALLBACK"
    )
    historical_registry_partial = (
        config.historical_level_registry_enabled
        and historical_registry.get("coverageClassification")
        == "PARTIAL_LOOKBACK"
    )
    fifteen_minute_ms = 15 * 60_000
    completed_15m_boundary_ms = (
        analysis_time_ms - analysis_time_ms % fifteen_minute_ms
    )
    signal_candle_open_ms = (
        completed_15m_boundary_ms - fifteen_minute_ms
    )
    signal_boundary_known = any(
        item.open_time_ms == signal_candle_open_ms
        and item.close_time_ms + 1 == completed_15m_boundary_ms
        for item in causal["15m"]
    )
    (
        coverage_for_range,
        observed_timeframe,
        observed_known_through_ms,
        observed_complete_to_signal,
    ) = _observed_history_candles(
        causal, known_before_ms=signal_candle_open_ms
    )
    observed = (
        build_observed_history_range(
            coverage_for_range,
            analysis_time_ms=analysis_time_ms,
            entry_price=entry_price,
            history_exhaustive_from_listing=bool(
                coverage_context["historyExhaustiveFromListing"]
            ),
            known_before_ms=signal_candle_open_ms,
        )
        if history_enabled and coverage_context["classificationUsable"]
        else None
    )
    if observed is not None:
        observed["observedHistorySourceTimeframe"] = observed_timeframe
        observed["signalCandleOpenMs"] = signal_candle_open_ms
        observed["signalCandleOpenSource"] = (
            "EXPECTED_15M_GRID_BOUNDARY"
        )
        observed["signalCandleBoundaryKnown"] = signal_boundary_known
        observed["observedHistoryKnownThroughMs"] = observed_known_through_ms
        observed["observedHistoryCompleteThroughSignalStart"] = bool(
            signal_boundary_known and observed_complete_to_signal
        )
        observed["allTimeHighKnown"] = bool(
            coverage_context["historyExhaustiveFromListing"]
            and signal_boundary_known
            and observed_complete_to_signal
        )
        observed["allTimeHighKnownReason"] = (
            "EXHAUSTIVE_FROM_LISTING_AND_COMPLETE_TO_SIGNAL_START"
            if observed["allTimeHighKnown"] else (
                "INCOMPLETE_TO_SIGNAL_START"
                if not signal_boundary_known or not observed_complete_to_signal
                else "HISTORY_NOT_EXHAUSTIVE_FROM_LISTING"
            )
        )
    price_coverage = (
        build_historical_price_coverage(
            tuple(
                item for item in causal["1h"]
                if item.close_time_ms + 1 <= signal_candle_open_ms
            ),
            analysis_time_ms=analysis_time_ms,
            entry_price=entry_price,
        )
        if history_enabled and coverage_context["classificationUsable"]
        else None
    )
    if price_coverage is not None:
        price_range_complete = bool(
            coverage_context["coverage1h"].get("requestedRangeComplete")
        )
        bucket_grid_coverage = _historical_bucket_grid_coverage(
            tuple(
                item for item in causal["1h"]
                if item.close_time_ms + 1 <= signal_candle_open_ms
            ),
            analysis_time_ms=analysis_time_ms,
            known_before_ms=signal_candle_open_ms,
            listing_start_ms=listing_start_ms,
            coverage_1h=coverage_context["coverage1h"],
        )
        older_range_complete = all(
            bucket_grid_coverage[label]["searchedRangeComplete"]
            for label, _, _ in BUCKETS
            if label != "RECENT"
        )
        price_coverage["evidenceAvailability"] = {
            "sourceTimeframe": "1h",
            "requestedRangeComplete": price_range_complete,
            "olderRangeComplete": older_range_complete,
            "bucketRangeCompleteness": copy.deepcopy(
                bucket_grid_coverage
            ),
            "positiveEvidenceUsable": True,
            "absenceInterpretable": older_range_complete,
            "reason": (
                None if older_range_complete
                else "INCOMPLETE_OLDER_30_180_RANGE"
            ),
        }
        for target in price_coverage.get("targets", {}).values():
            if not isinstance(target, dict):
                continue
            for bucket_label, bucket in target.get("buckets", {}).items():
                if not isinstance(bucket, dict):
                    continue
                bucket_availability = bucket_grid_coverage.get(
                    str(bucket_label), {}
                )
                bucket_range_complete = bool(
                    bucket_availability.get("searchedRangeComplete")
                )
                bucket_positive_observed = bool(
                    bucket.get("hasTradedInCorridor")
                )
                bucket_traded_bar_count_observed = int(
                    bucket.get("tradedBarCount") or 0
                )
                bucket_episode_count_observed = int(
                    bucket.get("distinctTradingEpisodes") or 0
                )
                bucket["hasTradedInCorridorObserved"] = (
                    bucket_positive_observed
                )
                bucket["tradedBarCountObserved"] = (
                    bucket_traded_bar_count_observed
                )
                bucket["distinctTradingEpisodesObserved"] = (
                    bucket_episode_count_observed
                )
                bucket["firstTradedAtMsObserved"] = bucket.get(
                    "firstTradedAtMs"
                )
                bucket["lastTradedAtMsObserved"] = bucket.get(
                    "lastTradedAtMs"
                )
                bucket["lastTradedAgeDaysObserved"] = bucket.get(
                    "lastTradedAgeDays"
                )
                bucket["searchedBarCountObserved"] = int(
                    bucket.get("searchedBarCount") or 0
                )
                bucket.update(copy.deepcopy(dict(bucket_availability)))
                bucket["hasTradedInCorridor"] = (
                    True if bucket_positive_observed else (
                        False if bucket_range_complete else None
                    )
                )
                # A positive observation proves presence on partial history,
                # but the total bar/episode count remains only a lower bound.
                bucket["tradedBarCount"] = (
                    bucket_traded_bar_count_observed
                    if bucket_range_complete else None
                )
                bucket["distinctTradingEpisodes"] = (
                    bucket_episode_count_observed
                    if bucket_range_complete else None
                )
                bucket["searchedBarCount"] = (
                    bucket["searchedBarCountObserved"]
                    if bucket_range_complete else None
                )
                for timestamp_field in (
                    "firstTradedAtMs", "lastTradedAtMs",
                    "lastTradedAgeDays",
                ):
                    if not bucket_range_complete:
                        bucket[timestamp_field] = None
                bucket["coverageEvidenceStatus"] = (
                    "POSITIVE_OBSERVED_IN_COMPLETE_RANGE"
                    if bucket_positive_observed and bucket_range_complete else (
                        "POSITIVE_OBSERVED_PARTIAL_COUNT"
                        if bucket_positive_observed else (
                            "ABSENT_IN_COMPLETE_RANGE"
                            if bucket_range_complete
                            else "UNKNOWN_INCOMPLETE_RANGE"
                        )
                    )
                )
            positive_observed = bool(target.get("hasOlderPriceCoverage"))
            observed_traded_bar_count = int(
                target.get("olderTradedBarCount") or 0
            )
            observed_episode_count = int(
                target.get("olderDistinctTradingEpisodes") or 0
            )
            target["positiveEvidenceObserved"] = positive_observed
            target["hasOlderPriceCoverageObserved"] = positive_observed
            target["olderTradedBarCountObserved"] = observed_traded_bar_count
            target["olderDistinctTradingEpisodesObserved"] = (
                observed_episode_count
            )
            target["lastOlderTradedAtMsObserved"] = target.get(
                "lastOlderTradedAtMs"
            )
            # A positive candle intersection remains usable even if the prefix is
            # incomplete; only a negative conclusion requires full coverage.
            target["positiveEvidenceUsable"] = True
            target["absenceInterpretable"] = older_range_complete
            target["countComplete"] = older_range_complete
            target["hasOlderPriceCoverage"] = (
                True if positive_observed else (
                    False if older_range_complete else None
                )
            )
            target["olderTradedBarCount"] = (
                observed_traded_bar_count
                if older_range_complete else None
            )
            target["olderDistinctTradingEpisodes"] = (
                observed_episode_count
                if older_range_complete else None
            )
            if not older_range_complete:
                target["lastOlderTradedAtMs"] = None
            target["coverageEvidenceStatus"] = (
                "POSITIVE_OBSERVED_IN_COMPLETE_RANGE"
                if positive_observed and older_range_complete else (
                    "POSITIVE_OBSERVED_PARTIAL_COUNT"
                    if positive_observed else (
                    "ABSENT_IN_COMPLETE_RANGE"
                    if older_range_complete else "UNKNOWN_INCOMPLETE_RANGE"
                    )
                )
            )

    def positive_macro_range_usable(timeframe: str) -> bool:
        timeframe_coverage = coverage_context[f"coverage{timeframe}"]
        return bool(
            timeframe_coverage.get("historyCoverageBars")
            and timeframe_coverage.get("status") not in {"ERROR", "MISSING"}
            and timeframe_coverage.get("missingInternalIntervalCount") == 0
            and timeframe_coverage.get("missingSuffixIntervalCount") == 0
        )

    macro_1h_floor = analysis_time_ms - config.macro_1h_max_lookback_days * DAY_MS
    macro_positive_source_usable = {
        timeframe: positive_macro_range_usable(timeframe)
        for timeframe in ("1h", "4h")
    }
    macro_causal = {
        "1h": (
            tuple(
                item for item in causal["1h"]
                if item.open_time_ms >= macro_1h_floor
            )
            if macro_positive_source_usable["1h"]
            else ()
        ),
        "4h": (
            causal["4h"]
            if macro_positive_source_usable["4h"]
            else ()
        ),
    }
    macro_registry = (
        build_macro_structure_registry(
            macro_causal, analysis_time_ms=analysis_time_ms
        )
        if config.macro_structure_memory_enabled
        and coverage_context["classificationUsable"]
        else {
            "registryPolicy": "DISABLED_OR_COVERAGE_ERROR",
            "actionable": False,
            "researchOnly": True,
            "referenceAtrByTimeframe": {},
            "references": [],
            "referenceCount": 0,
        }
    )
    macro_targets = build_macro_target_context(
        macro_registry,
        entry_price=entry_price,
        historical_price_coverage=price_coverage or {"targets": {}},
    )
    macro_registry["evidenceAvailabilityByTimeframe"] = {
        timeframe: {
            "available": bool(
                config.macro_structure_memory_enabled
                and macro_causal[timeframe]
            ),
            "positiveEvidenceUsable": bool(
                config.macro_structure_memory_enabled
                and macro_positive_source_usable[timeframe]
            ),
            "requestedRangeComplete": bool(
                coverage_context[f"coverage{timeframe}"].get(
                    "requestedRangeComplete"
                )
            ),
            "reason": (
                "FEATURE_DISABLED"
                if not config.macro_structure_memory_enabled
                else (
                    (
                        None
                        if coverage_context[f"coverage{timeframe}"].get(
                            "requestedRangeComplete"
                        )
                        else "PREFIX_INCOMPLETE_POSITIVE_EVIDENCE_ONLY"
                    )
                    if macro_causal[timeframe]
                    else (
                        "NATURALLY_EMPTY_COMPLETE_RANGE"
                        if coverage_context[f"coverage{timeframe}"].get(
                            "requestedRangeComplete"
                        )
                        and not coverage_context[f"coverage{timeframe}"].get(
                            "historyCoverageBars"
                        )
                        else "GAPPED_SUFFIX_MISSING_OR_EMPTY_CAUSAL_RANGE"
                    )
                )
            ),
        }
        for timeframe in ("1h", "4h")
    }
    macro_absence_interpretable = bool(
        config.macro_structure_memory_enabled
        and coverage_context["classificationUsable"]
        and all(
            coverage_context[f"coverage{timeframe}"].get(
                "requestedRangeComplete"
            )
            for timeframe in ("1h", "4h")
        )
    )
    macro_targets["evidenceAvailability"] = {
        "positiveEvidenceUsable": bool(
            config.macro_structure_memory_enabled
            and coverage_context["classificationUsable"]
            and any(macro_positive_source_usable.values())
        ),
        "absenceInterpretable": macro_absence_interpretable,
        "requestedRangeCompleteByTimeframe": {
            timeframe: bool(
                coverage_context[f"coverage{timeframe}"].get(
                    "requestedRangeComplete"
                )
            )
            for timeframe in ("1h", "4h")
        },
    }
    for target in macro_targets.get("targets", {}).values():
        if not isinstance(target, dict):
            continue
        reference_observed = bool(target.get("macroReferenceExists"))
        resistance_observed = bool(target.get("macroResistanceExists"))
        support_observed = bool(target.get("macroSupportExists"))
        resistance_count_observed = int(
            target.get("macroResistanceCount") or 0
        )
        support_count_observed = int(target.get("macroSupportCount") or 0)
        nearest_resistance_observed = copy.deepcopy(
            target.get("nearestMacroResistance")
        )
        nearest_support_observed = copy.deepcopy(
            target.get("nearestMacroSupport")
        )
        reference_ids_observed = list(target.get("referenceIds") or [])
        target["macroPositiveEvidenceObserved"] = reference_observed
        target["macroReferenceObserved"] = reference_observed
        target["qualifiedMacroReferenceObserved"] = reference_observed
        target["macroResistanceObserved"] = resistance_observed
        target["qualifiedMacroResistanceObserved"] = resistance_observed
        target["macroSupportObserved"] = support_observed
        target["qualifiedMacroSupportObserved"] = support_observed
        target["macroResistanceCountObserved"] = resistance_count_observed
        target["macroSupportCountObserved"] = support_count_observed
        target["nearestMacroResistanceObserved"] = (
            nearest_resistance_observed
        )
        target["nearestMacroSupportObserved"] = nearest_support_observed
        target["referenceIdsObserved"] = reference_ids_observed
        target["macroPositiveEvidenceUsable"] = bool(
            macro_targets["evidenceAvailability"]["positiveEvidenceUsable"]
        )
        target["macroResistanceAbsenceInterpretable"] = (
            macro_absence_interpretable
        )
        target["macroSupportAbsenceInterpretable"] = (
            macro_absence_interpretable
        )
        target["macroReferenceAbsenceInterpretable"] = (
            macro_absence_interpretable
        )
        reference_known = (
            True if reference_observed else (
                False if macro_absence_interpretable else None
            )
        )
        resistance_known = (
            True if resistance_observed else (
                False if macro_absence_interpretable else None
            )
        )
        support_known = (
            True if support_observed else (
                False if macro_absence_interpretable else None
            )
        )
        target["macroReferenceExists"] = reference_known
        target["qualifiedMacroReferenceExists"] = reference_known
        target["macroResistanceExists"] = resistance_known
        target["qualifiedMacroResistanceExists"] = resistance_known
        target["macroSupportExists"] = support_known
        target["qualifiedMacroSupportExists"] = support_known
        target["macroResistanceCount"] = (
            resistance_count_observed
            if macro_absence_interpretable else None
        )
        target["macroSupportCount"] = (
            support_count_observed
            if macro_absence_interpretable else None
        )
        # A prefix-incomplete registry proves a seen reference exists, but it
        # cannot prove that reference is globally nearest or that the observed
        # ID list is exhaustive.
        target["nearestMacroResistance"] = (
            nearest_resistance_observed
            if macro_absence_interpretable else None
        )
        target["nearestMacroSupport"] = (
            nearest_support_observed
            if macro_absence_interpretable else None
        )
        target["referenceIds"] = (
            reference_ids_observed
            if macro_absence_interpretable else None
        )
        target["macroCountComplete"] = macro_absence_interpretable
        target["macroNearestComplete"] = macro_absence_interpretable
        target["macroReferenceListComplete"] = (
            macro_absence_interpretable
        )
        target["macroReferenceEvidenceStatus"] = (
            "POSITIVE_OBSERVED_IN_COMPLETE_RANGE"
            if reference_observed and macro_absence_interpretable else (
                "POSITIVE_OBSERVED_PARTIAL_COUNT"
                if reference_observed else (
                "ABSENT_IN_COMPLETE_RANGE"
                if macro_absence_interpretable else "UNKNOWN_INCOMPLETE_RANGE"
                )
            )
        )
        target["macroResistanceEvidenceStatus"] = (
            "POSITIVE_OBSERVED_IN_COMPLETE_RANGE"
            if resistance_observed and macro_absence_interpretable else (
                "POSITIVE_OBSERVED_PARTIAL_COUNT"
                if resistance_observed else (
                "ABSENT_IN_COMPLETE_RANGE"
                if macro_absence_interpretable else "UNKNOWN_INCOMPLETE_RANGE"
                )
            )
        )
        target["macroSupportEvidenceStatus"] = (
            "POSITIVE_OBSERVED_IN_COMPLETE_RANGE"
            if support_observed and macro_absence_interpretable else (
                "POSITIVE_OBSERVED_PARTIAL_COUNT"
                if support_observed else (
                "ABSENT_IN_COMPLETE_RANGE"
                if macro_absence_interpretable else "UNKNOWN_INCOMPLETE_RANGE"
                )
            )
        )

    target_aware, recent_tp3, recent_positive_only_from_partial = (
        _recent_tp3_obstruction_evidence(
            recent_shadow, entry_price=entry_price,
        )
    )
    recent_local_evidence = _recent_local_evidence(
        recent_shadow,
        recent_raw_obstruction_tp3=recent_tp3,
        positive_only_from_partial=recent_positive_only_from_partial,
    )

    if (
        observed is not None
        and price_coverage is not None
        and config.macro_structure_memory_enabled
    ):
        state, classification_reasons, classification_evidence = _classification(
            coverage_context=coverage_context,
            observed=observed,
            historical_price_coverage=price_coverage,
            macro_target_context=macro_targets,
            recent_raw_obstruction_tp3=recent_tp3,
            historical_min_coverage_days=config.historical_min_coverage_days,
            recent_local_evidence_interpretable=bool(
                recent_local_evidence["absenceInterpretable"]
            ),
        )
    else:
        state, classification_reasons = None, [
            (
                "MACRO_STRUCTURE_MEMORY_DISABLED"
                if history_enabled
                and not config.macro_structure_memory_enabled
                else "HISTORICAL_CONTEXT_DISABLED_OR_COVERAGE_ERROR"
            )
        ]
        classification_evidence = {
            "classificationUsable": False,
            "historicalContextEnabled": history_enabled,
            "coverageStatus": coverage_context.get("status"),
        }

    role_context = (
        build_role_lifecycle_context(
            native_recent_snapshot,
            analysis_time_ms=analysis_time_ms,
            entry_price=entry_price,
            suppressed_max_distance_pct=config.suppressed_level_max_distance_pct,
            zone_timestamps_by_id=zone_timestamps_by_id,
            shared_kernel_result=shared_role_lifecycle_kernel_result,
        )
        if (
            config.role_lifecycle_research_enabled
            or config.shadow_directional_v2_enabled
        )
        else None
    )
    timestamp_collector = (
        (zone_timestamps_by_id or {}).get("__collector__", {})
        if isinstance(zone_timestamps_by_id, Mapping) else {}
    )
    timestamp_collector_error = (
        timestamp_collector.get("error")
        if isinstance(timestamp_collector, Mapping) else None
    )
    timestamp_coverage = (
        role_context.get("explicitTimestampCoverage", {})
        if isinstance(role_context, Mapping) else {}
    )
    timestamp_coverage_partial = bool(
        timestamp_coverage.get("status") == "PARTIAL"
    )
    timestamp_coverage_status = timestamp_coverage.get("status")
    if role_context is not None and not config.shadow_directional_v2_enabled:
        for level in role_context.get("levels", []):
            level["directionalEligibleShadowV2"] = None
            level["directionalConfidenceShadow"] = None
        for field in (
            "nearestGeometricSupport", "nearestGeometricResistance",
        ):
            if isinstance(role_context.get(field), dict):
                role_context[field]["directionalEligibleShadowV2"] = None
                role_context[field]["directionalConfidenceShadow"] = None
        for field in (
            "suppressedSupports",
            "suppressedResistances",
            "suppressedDirectionalSupports",
            "suppressedDirectionalResistances",
        ):
            for level in role_context.get(field, []):
                if isinstance(level, dict):
                    level["directionalEligibleShadowV2"] = None
                    level["directionalConfidenceShadow"] = None

    frozen_hypothesis_eligibility = _frozen_hypothesis_eligibility(
        state=state,
        classification_evidence=classification_evidence,
        role_context=role_context,
    )

    return {
        "marketStructureResearchVersion": MARKET_STRUCTURE_RESEARCH_VERSION,
        "status": (
            "ERROR"
            if coverage_required and coverage_context["status"] == "ERROR"
            else (
                "PARTIAL"
                if coverage_required and (
                    coverage_context["status"] == "PARTIAL"
                    or bool(acquisition_errors_by_timeframe)
                )
                or bool(timestamp_collector_error)
                or timestamp_coverage_partial
                or historical_registry_error
                or historical_registry_partial
                else "AVAILABLE"
            )
        ),
        "decisionImpact": "SHADOW_ONLY",
        "productionConsumersAllowed": False,
        "featureFlags": {
            "HISTORICAL_STRUCTURE_CONTEXT_ENABLED": config.historical_structure_context_enabled,
            "MACRO_STRUCTURE_MEMORY_ENABLED": config.macro_structure_memory_enabled,
            "ROLE_LIFECYCLE_RESEARCH_ENABLED": config.role_lifecycle_research_enabled,
            "SHADOW_DIRECTIONAL_V2_ENABLED": config.shadow_directional_v2_enabled,
            "HISTORICAL_LEVEL_REGISTRY_ENABLED": (
                config.historical_level_registry_enabled
            ),
        },
        "metadata": {
            "semanticManifestHash": (
                MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH
            ),
            "kernelDirectionalSemanticManifestHash": (
                KERNEL_DIRECTIONAL_SEMANTIC_MANIFEST_HASH
            ),
            "kernelDirectionalVersion": KERNEL_DIRECTIONAL_VERSION,
            "roleEpisodeOriginVersion": ROLE_EPISODE_ORIGIN_VERSION,
            "roleEpisodeOriginSemanticManifestHash": (
                ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH
            ),
            "geometricSupportSelectorVersion": (
                GEOMETRIC_SUPPORT_SELECTOR_VERSION
            ),
            "geometricSupportSelectorSemanticManifestHash": (
                GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH
            ),
            "historicalContextVersion": HISTORICAL_CONTEXT_VERSION,
            "historicalLevelRegistryVersion": (
                HISTORICAL_LEVEL_REGISTRY_VERSION
            ),
            "historicalLevelRegistrySemanticManifestHash": (
                HISTORICAL_LEVEL_REGISTRY_SEMANTIC_MANIFEST_HASH
            ),
            "macroStructureMemoryVersion": MACRO_STRUCTURE_MEMORY_VERSION,
            "roleLifecycleVersion": ROLE_LIFECYCLE_VERSION,
            "recentStructureLookbackDays": config.recent_structure_lookback_days,
            "macro1hMaxLookbackDays": config.macro_1h_max_lookback_days,
            "historicalLevelRegistry1hLookbackDays": (
                config.historical_level_registry_1h_lookback_days
            ),
            "macro4hHistoryPolicy": config.macro_4h_history_policy,
            "historicalMinCoverageDays": config.historical_min_coverage_days,
            "macroQualificationVersion": MACRO_QUALIFICATION_VERSION,
            "policyRequestedStartMsByTimeframe": request_starts,
            "acquisitionStartMsByTimeframe": dict(
                acquisition_start_ms_by_timeframe or {}
            ),
            "acquisitionByTimeframe": copy.deepcopy(causal_acquisition),
            "explicitTimestampCollection": {
                "status": (
                    "ERROR_SHADOW_ONLY"
                    if timestamp_collector_error else (
                        "PARTIAL"
                        if timestamp_coverage_partial else (
                            "NOT_REQUESTED"
                            if role_context is None else (
                                "NOT_APPLICABLE"
                                if timestamp_coverage_status == "NOT_APPLICABLE"
                                else "AVAILABLE"
                            )
                        )
                    )
                ),
                "architectureVersion": (
                    "RESEARCH_SERIALIZED_EXPLICIT_TIMESTAMPS_V2"
                ),
                "error": timestamp_collector_error,
                "coverage": copy.deepcopy(dict(timestamp_coverage)),
            },
        },
        "historyCoverageContext": coverage_context if coverage_required else None,
        "observedHistoryRange": observed,
        "historicalPriceCoverage": price_coverage,
        "macroStructureMemory": {
            "registry": macro_registry,
            "targetContext": macro_targets,
        },
        "historicalLevelRegistry": historical_registry,
        "recentStructureContext": {
            "basis": "UNCHANGED_RECENT_TARGET_AWARE_STRUCTURE",
            "rawObstructionCountToTP3": recent_tp3,
            "evidenceAvailability": recent_local_evidence,
            "research30dRequestedRangeComplete": bool(
                coverage_context["coverage15m"].get("requestedRangeComplete")
            ),
            "targetAwareStructureVersion": (
                None if target_aware is None else target_aware.get("version")
            ),
        },
        "structureCoverageState": state,
        "structureCoverageClassificationReasons": classification_reasons,
        "structureCoverageClassificationEvidence": classification_evidence,
        "roleLifecycleContext": copy.deepcopy(role_context),
        "frozenHypothesisEligibility": frozen_hypothesis_eligibility,
    }
