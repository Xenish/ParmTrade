"""Action-specific, cluster-aware evidence utilities for role policy research.

Nothing in this module changes runtime decisions.  It produces evidence records
which a later, separately reviewed ENFORCE release could consume.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite, sqrt
import random
from statistics import NormalDist, mean, median, stdev
from typing import Any, Callable, Iterable, Mapping, Sequence


OFFLINE_VALIDATION_MIN_OUTCOME_COVERAGE = 0.95
LIVE_CANARY_MIN_OUTCOME_COVERAGE = 0.80
DEFAULT_BOOTSTRAP_ITERATIONS = 10_000
FOUR_DAY_MS = 4 * 24 * 60 * 60 * 1000
DEFAULT_MINIMUM_DECISIVE_N_PER_FOUR_DAY_BLOCK = 20

PRIMARY_ENFORCEMENT_HYPOTHESES = (
    "FRESH_UNPROVEN_FORCE_WATCH",
    "NEW_ROLE_UNCONFIRMED_FORCE_WATCH",
    "FAILED_CURRENT_ROLE_REJECT",
)

ACTION_SPECIFIC_ENDPOINTS = {
    "FORCE_WATCH": {
        "design": "PAIRED_CANONICAL_EPISODE",
        "primary": (
            "DELAYED_MINUS_FIRST_FORCE_WATCH_BLOCK_TP3_FIRST_RATE"
        ),
        "baselineOutcome": "forceWatchBaselineOutcome",
        "baselineEntryTime": "firstForceWatchBlockAtMs",
        "baselineEntryPrice": "firstForceWatchBlockPrice",
        "canonicalOriginalEntryRole": "STATIC_OPPORTUNITY_TELEMETRY_ONLY",
        "policyPathOutcomeCoverage": {
            "numerator": (
                "NATURAL_NEVER_ENTRY_N_PLUS_ENTRY_WITH_DELAYED_COMPLETE_N"
            ),
            "denominator": "CLASS_N",
            "endOfDataOrPathCensored": "COUNT_AS_MISSING_COVERAGE",
            "unresolvedPath": "COUNT_AS_MISSING_COVERAGE",
        },
        "prePolicyPassPathQuality": {
            "statusField": "prePolicyPassPathStatus",
            "completeStatus": "COMPLETE",
            "censoredStatus": "POLICY_OUTCOME_CENSORED",
            "unavailableTouchFlags": "NULL_AND_EXCLUDED",
            "winnerMissedDenominator": "EVALUABLE_PRE_POLICY_PASS_PATH_N",
        },
        "reportedAxes": {
            "tpSl": {
                "fields": ("TP3_FIRST", "SL3_FIRST"),
                "denominator": "PER_ARM_DECISIVE_N",
            },
            "mfe": {
                "fields": ("MFE_GE_1", "MFE_GE_3"),
                "denominator": "PER_ARM_COMPLETE_OUTCOME_N",
            },
            "mae": {
                "fields": ("MAE_LE_NEG_5", "MAE_LE_NEG_10"),
                "denominator": "PER_ARM_COMPLETE_OUTCOME_N",
            },
        },
        "pairedGoodSacrifice": {
            "goodDefinition": "TP3_FIRST_OR_MFE_GE_3",
            "numerator": "BASELINE_GOOD_AND_DELAYED_NOT_GOOD",
            "denominator": "EVALUABLE_BASELINE_GOOD_N",
            "naturalNeverEntry": "COUNT_AS_SACRIFICE",
            "censoredDelayedOutcome": "EXCLUDE",
        },
        "pairedBadCapture": {
            "badDefinition": "SL3_FIRST_OR_MAE_LE_NEG_5",
            "numerator": "BASELINE_BAD_AND_DELAYED_NOT_BAD",
            "denominator": "EVALUABLE_BASELINE_BAD_N",
            "naturalNeverEntry": "COUNT_AS_CAPTURE",
            "censoredDelayedOutcome": "EXCLUDE",
        },
        "guardrails": (
            "winnerMissedBeforeReleaseRate",
            "mfe3SacrificeRate",
            "pairedGoodSacrificeRate",
            "pairedBadCaptureRate",
            "releaseRate",
            "hypotheticalEntryRate",
            "watchDurationMinutes",
            "timeToHypotheticalEntryMinutes",
            "postReleaseWaitMinutes",
        ),
        "contextualComparator": "ESTABLISHED_CURRENT_ROLE",
        "originalEntryContextualComparators": {
            "role": "SECONDARY_NON_PROMOTIONAL_STATIC_CONTEXT",
            "reportedAxes": "TP_SL_MFE_MAE_BOTH_ARMS",
            "comparators": (
                "ESTABLISHED_CURRENT_ROLE",
                "ALL_APPLICABLE_CANDIDATES",
                "LEGACY_PASS_THROUGH_COHORT",
            ),
            "legacyComparator": (
                "UNAVAILABLE_UNTIL_FROZEN_EXACT_DEFINITION_AND_ROW_TAG"
            ),
        },
    },
    "REJECT": {
        "design": "CLASS_VS_FROZEN_COMPARATOR",
        "primary": "COMPARATOR_MINUS_CLASS_TP3_FIRST_RATE",
        "reportedAxes": {
            "tpSl": {
                "fields": ("TP3_FIRST", "SL3_FIRST"),
                "denominator": "PER_ARM_DECISIVE_N",
            },
            "mfe": {
                "fields": ("MFE_GE_1", "MFE_GE_3"),
                "denominator": "PER_ARM_COMPLETE_OUTCOME_N",
            },
            "mae": {
                "fields": ("MAE_LE_NEG_5", "MAE_LE_NEG_10"),
                "denominator": "PER_ARM_COMPLETE_OUTCOME_N",
            },
        },
        "axisSpecificSacrificeCapture": {
            "TP3_FIRST": {
                "interpretation": "GOOD_SACRIFICE",
                "numerator": "CLASS_TP3_FIRST_N",
                "denominator": "FROZEN_COMPARATOR_TP3_FIRST_N",
            },
            "MFE_GE_1": {
                "interpretation": "GOOD_SACRIFICE",
                "numerator": "CLASS_MFE_GE_1_N",
                "denominator": "FROZEN_COMPARATOR_MFE_GE_1_N",
            },
            "MFE_GE_3": {
                "interpretation": "GOOD_SACRIFICE",
                "numerator": "CLASS_MFE_GE_3_N",
                "denominator": "FROZEN_COMPARATOR_MFE_GE_3_N",
            },
            "SL3_FIRST": {
                "interpretation": "BAD_CAPTURE",
                "numerator": "CLASS_SL3_FIRST_N",
                "denominator": "FROZEN_COMPARATOR_SL3_FIRST_N",
            },
            "MAE_LE_NEG_5": {
                "interpretation": "BAD_CAPTURE",
                "numerator": "CLASS_MAE_LE_NEG_5_N",
                "denominator": "FROZEN_COMPARATOR_MAE_LE_NEG_5_N",
            },
            "MAE_LE_NEG_10": {
                "interpretation": "BAD_CAPTURE",
                "numerator": "CLASS_MAE_LE_NEG_10_N",
                "denominator": "FROZEN_COMPARATOR_MAE_LE_NEG_10_N",
            },
        },
        "compositionTelemetry": {
            "classGoodDefinition": "TP3_FIRST_OR_MFE_GE_3",
            "classBadDefinition": "SL3_FIRST_OR_MAE_LE_NEG_5",
            "denominator": "COMPLETE_CLASS_OUTCOME_N",
        },
        "guardrails": (
            "tp3GoodSacrificeRate",
            "mfeGe1GoodSacrificeRate",
            "mfeGe3GoodSacrificeRate",
            "sl3BadCaptureRate",
            "maeLeNeg5BadCaptureRate",
            "maeLeNeg10BadCaptureRate",
        ),
        "primarySacrificeCaptureUniverseComparator": (
            "ALL_APPLICABLE_CANDIDATES"
        ),
        "contextualComparator": "ESTABLISHED_CURRENT_ROLE",
        "disjointComparatorSacrificeCaptureDenominatorsAllowed": False,
        "legacySacrificeCaptureRequiresFrozenTaggedSupersetUniverse": True,
        "comparators": (
            "ESTABLISHED_CURRENT_ROLE",
            "ALL_APPLICABLE_CANDIDATES",
            "LEGACY_PASS_THROUGH_COHORT",
        ),
    },
}


def minimum_outcome_coverage(validation_context: str) -> float:
    context = str(validation_context).upper()
    if context == "OFFLINE_VALIDATION":
        return OFFLINE_VALIDATION_MIN_OUTCOME_COVERAGE
    if context == "LIVE_CANARY":
        return LIVE_CANARY_MIN_OUTCOME_COVERAGE
    raise ValueError("validation_context must be OFFLINE_VALIDATION or LIVE_CANARY")


def _outcome(row: Mapping[str, Any], key: str) -> Mapping[str, Any] | None:
    value = row.get(key)
    return value if isinstance(value, Mapping) else None


def _touch_score(outcome: Mapping[str, Any] | None) -> int | None:
    if not outcome or outcome.get("outcomeTrackingStatus") != "COMPLETE":
        return None
    touch = outcome.get("firstTouchOutcome")
    if touch == "TP3_BEFORE_SL3":
        return 1
    if touch == "SL3_BEFORE_TP3":
        return 0
    return None


def _mfe3(outcome: Mapping[str, Any] | None) -> bool | None:
    return _threshold_flag(outcome, "MFE", 3)


def _threshold_flag(
    outcome: Mapping[str, Any] | None,
    axis: str,
    threshold: int,
) -> bool | None:
    if not outcome or outcome.get("outcomeTrackingStatus") != "COMPLETE":
        return None
    if axis == "MFE":
        flag_names = (
            f"MFE_GE_{threshold}_FROM_SIGNAL",
            f"MFE_GE_{threshold}_FROM_HYPOTHETICAL_ENTRY",
        )
        value_names = ("MFE_FROM_SIGNAL", "MFE_FROM_HYPOTHETICAL_ENTRY")
        compare = lambda value: float(value) >= float(threshold)
    elif axis == "MAE":
        flag_names = (
            f"MAE_LE_NEG_{threshold}_FROM_SIGNAL",
            f"MAE_LE_NEG_{threshold}_FROM_HYPOTHETICAL_ENTRY",
        )
        value_names = ("MAE_FROM_SIGNAL", "MAE_FROM_HYPOTHETICAL_ENTRY")
        compare = lambda value: float(value) <= -float(threshold)
    else:
        raise ValueError("axis must be MFE or MAE")
    for key in flag_names:
        if key in outcome:
            return bool(outcome[key])
    for key in value_names:
        if outcome.get(key) is not None:
            return compare(outcome[key])
    # A COMPLETE outcome produced by the frozen schema always owns these
    # flags. Missing flags are therefore a false threshold hit, not a censored
    # observation; the schema/version identity protects mixed legacy cohorts.
    return False


def _is_good(outcome: Mapping[str, Any] | None) -> bool | None:
    if not outcome or outcome.get("outcomeTrackingStatus") != "COMPLETE":
        return None
    return _touch_score(outcome) == 1 or _threshold_flag(outcome, "MFE", 3) is True


def _is_bad(outcome: Mapping[str, Any] | None) -> bool | None:
    if not outcome or outcome.get("outcomeTrackingStatus") != "COMPLETE":
        return None
    return _touch_score(outcome) == 0 or _threshold_flag(outcome, "MAE", 5) is True


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _axis_summary(
    outcomes: Iterable[Mapping[str, Any] | None],
) -> dict[str, Any]:
    complete = [
        outcome for outcome in outcomes
        if outcome and outcome.get("outcomeTrackingStatus") == "COMPLETE"
    ]
    scores = [_touch_score(outcome) for outcome in complete]
    decisive = [score for score in scores if score is not None]
    tp3 = sum(score == 1 for score in decisive)
    sl3 = sum(score == 0 for score in decisive)
    mfe1 = sum(_threshold_flag(outcome, "MFE", 1) is True for outcome in complete)
    mfe3 = sum(_threshold_flag(outcome, "MFE", 3) is True for outcome in complete)
    mae5 = sum(_threshold_flag(outcome, "MAE", 5) is True for outcome in complete)
    mae10 = sum(_threshold_flag(outcome, "MAE", 10) is True for outcome in complete)
    good = sum(_is_good(outcome) is True for outcome in complete)
    bad = sum(_is_bad(outcome) is True for outcome in complete)
    return {
        "completeN": len(complete),
        "decisiveN": len(decisive),
        "tp3FirstN": tp3,
        "tp3FirstRate": _rate(tp3, len(decisive)),
        "sl3FirstN": sl3,
        "sl3FirstRate": _rate(sl3, len(decisive)),
        "mfeGe1N": mfe1,
        "mfeGe1Rate": _rate(mfe1, len(complete)),
        "mfeGe3N": mfe3,
        "mfeGe3Rate": _rate(mfe3, len(complete)),
        "maeLeNeg5N": mae5,
        "maeLeNeg5Rate": _rate(mae5, len(complete)),
        "maeLeNeg10N": mae10,
        "maeLeNeg10Rate": _rate(mae10, len(complete)),
        "goodN": good,
        "badN": bad,
    }


def _prefixed_axis_metrics(prefix: str, summary: Mapping[str, Any]) -> dict[str, Any]:
    return {
        f"{prefix}{name[0].upper()}{name[1:]}": value
        for name, value in summary.items()
    }


def _force_watch_baseline(
    row: Mapping[str, Any],
) -> tuple[Mapping[str, Any] | None, str | None]:
    """Return the exact intervention baseline or an ineligibility reason.

    FORCE_WATCH begins only when a raw CONFIRMED candidate is actually capped.
    The canonical signal-time outcome remains useful opportunity telemetry, but
    substituting it here would estimate a different intervention.
    """

    baseline = _outcome(row, "forceWatchBaselineOutcome")
    block_time = row.get("firstForceWatchBlockAtMs")
    block_price = row.get("firstForceWatchBlockPrice")
    if block_time is None or block_price is None:
        return None, "MISSING_FIRST_FORCE_WATCH_BLOCK_ANCHOR"
    if baseline is None:
        return None, "MISSING_FORCE_WATCH_BASELINE_OUTCOME"
    if row.get("forceWatchBaselineEntryAnchorValid") is False:
        return None, "INVALID_FORCE_WATCH_BASELINE_ANCHOR"
    try:
        anchor_matches = (
            int(baseline.get("entryTimeMs")) == int(block_time)
            and float(baseline.get("entryPrice")) == float(block_price)
        )
    except (TypeError, ValueError):
        anchor_matches = False
    if not anchor_matches:
        return None, "INVALID_FORCE_WATCH_BASELINE_ANCHOR"
    if baseline.get("outcomeTrackingStatus") != "COMPLETE":
        return baseline, "CENSORED_FORCE_WATCH_BASELINE_OUTCOME"
    return baseline, None


def paired_force_watch_endpoint(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Compare first real FORCE_WATCH block and delayed entry in one episode."""

    episodes = list(rows)
    paired_differences: list[int] = []
    force_watch_baseline_complete = 0
    delayed_complete = 0
    policy_released = 0
    hypothetical_entries = 0
    missed_winners = 0
    mfe3_sacrifices = 0
    evaluable_original_mfe3 = 0
    paired_good_sacrifices = 0
    paired_good_sacrifice_evaluable = 0
    paired_bad_captures = 0
    paired_bad_capture_evaluable = 0
    durations: list[float] = []
    times_to_entry: list[float] = []
    post_release_waits: list[float] = []
    policy_path_evaluable = 0
    policy_path_censored = 0
    policy_path_pending = 0
    pre_policy_pass_path_evaluable = 0
    pre_policy_pass_path_censored = 0
    pre_policy_pass_path_pending = 0
    missed_winner_evaluable = 0
    improved = 0
    worsened = 0
    baseline_ineligibility_counts: dict[str, int] = defaultdict(int)
    valid_baselines: list[Mapping[str, Any]] = []
    delayed_outcomes: list[Mapping[str, Any] | None] = []
    for row in episodes:
        baseline, baseline_ineligibility = _force_watch_baseline(row)
        delayed = _outcome(row, "delayedEntryOutcome")
        if baseline_ineligibility is None:
            force_watch_baseline_complete += 1
            valid_baselines.append(baseline)
        else:
            baseline_ineligibility_counts[baseline_ineligibility] += 1
        delayed_outcomes.append(delayed)
        if row.get("firstPolicyPassAtMs") is not None:
            policy_released += 1
        has_entry = (
            row.get("firstHypotheticalEntryAtMs") is not None or delayed is not None
        )
        if has_entry:
            hypothetical_entries += 1
        if delayed and delayed.get("outcomeTrackingStatus") == "COMPLETE":
            delayed_complete += 1
        baseline_score = (
            _touch_score(baseline) if baseline_ineligibility is None else None
        )
        delayed_score = _touch_score(delayed)
        if baseline_score is not None and delayed_score is not None:
            difference = delayed_score - baseline_score
            paired_differences.append(difference)
            improved += difference > 0
            worsened += difference < 0
        was_mfe3 = (
            _mfe3(baseline) if baseline_ineligibility is None else None
        )
        delayed_mfe3 = _mfe3(delayed)
        baseline_good = (
            _is_good(baseline) if baseline_ineligibility is None else None
        )
        delayed_good = _is_good(delayed)
        baseline_bad = (
            _is_bad(baseline) if baseline_ineligibility is None else None
        )
        delayed_bad = _is_bad(delayed)
        natural_never_entry = (
            row.get(
                "wouldNeverEnterWithinLifecycle",
                row.get("wouldNeverReleaseWithinLifecycle"),
            ) is True
            and row.get("firstHypotheticalEntryAtMs") is None
            and delayed is None
            and row.get("entryObservationCensoring") is None
        )
        path_has_explicit_censoring = (
            row.get("releaseObservationCensoring") is not None
            or row.get("entryObservationCensoring") is not None
            or (
                delayed is not None
                and delayed.get("outcomeTrackingStatus")
                == "POLICY_OUTCOME_CENSORED"
            )
        )
        delayed_is_complete = (
            delayed is not None
            and delayed.get("outcomeTrackingStatus") == "COMPLETE"
        )
        if path_has_explicit_censoring:
            policy_path_censored += 1
        elif natural_never_entry or (has_entry and delayed_is_complete):
            policy_path_evaluable += 1
        else:
            policy_path_pending += 1
        pre_path_status = row.get("prePolicyPassPathStatus")
        if pre_path_status == "COMPLETE":
            pre_policy_pass_path_evaluable += 1
        elif pre_path_status == "POLICY_OUTCOME_CENSORED":
            pre_policy_pass_path_censored += 1
        else:
            pre_policy_pass_path_pending += 1
        if baseline_good is True:
            if natural_never_entry:
                paired_good_sacrifice_evaluable += 1
                paired_good_sacrifices += 1
            elif delayed_good is not None:
                paired_good_sacrifice_evaluable += 1
                paired_good_sacrifices += delayed_good is False
        if baseline_bad is True:
            if natural_never_entry:
                paired_bad_capture_evaluable += 1
                paired_bad_captures += 1
            elif delayed_bad is not None:
                paired_bad_capture_evaluable += 1
                paired_bad_captures += delayed_bad is False
        if was_mfe3:
            # A natural lifecycle close before any hypothetical entry is a
            # genuine full sacrifice.  End-of-data and delayed path censoring
            # are not evidence in either direction and stay out of the rate.
            if natural_never_entry:
                evaluable_original_mfe3 += 1
                mfe3_sacrifices += 1
            elif delayed_mfe3 is not None:
                evaluable_original_mfe3 += 1
                if delayed_mfe3 is False:
                    mfe3_sacrifices += 1
        if baseline_ineligibility is None and pre_path_status == "COMPLETE":
            missed_winner_evaluable += 1
            if (
                row.get("tp3TouchedBeforePolicyPass") is True
                or (natural_never_entry and was_mfe3 is True)
            ):
                missed_winners += 1
        duration = row.get("watchDurationMinutes")
        if duration is not None:
            durations.append(float(duration))
        time_to_entry = row.get("timeToHypotheticalEntryMinutes")
        if time_to_entry is not None:
            times_to_entry.append(float(time_to_entry))
        post_release_wait = row.get("postReleaseWaitMinutes")
        if post_release_wait is not None:
            post_release_waits.append(float(post_release_wait))
    n = len(episodes)
    paired_n = len(paired_differences)
    baseline_axes = _axis_summary(valid_baselines)
    delayed_axes = _axis_summary(delayed_outcomes)
    return {
        "classN": n,
        "pairedDecisiveN": paired_n,
        "primaryEffectPctPoints": (
            100.0 * mean(paired_differences) if paired_differences else None
        ),
        "improvedDiscordantN": improved,
        "worsenedDiscordantN": worsened,
        **_prefixed_axis_metrics("forceWatchBaseline", baseline_axes),
        **_prefixed_axis_metrics("delayed", delayed_axes),
        "pairedGoodSacrificeN": paired_good_sacrifices,
        "pairedGoodSacrificeEvaluableBaselineGoodN": (
            paired_good_sacrifice_evaluable
        ),
        "pairedGoodSacrificeRate": _rate(
            paired_good_sacrifices, paired_good_sacrifice_evaluable
        ),
        "pairedBadCaptureN": paired_bad_captures,
        "pairedBadCaptureEvaluableBaselineBadN": (
            paired_bad_capture_evaluable
        ),
        "pairedBadCaptureRate": _rate(
            paired_bad_captures, paired_bad_capture_evaluable
        ),
        "releaseRate": policy_released / n if n else None,
        "hypotheticalEntryRate": hypothetical_entries / n if n else None,
        "forceWatchBaselineOutcomeCoverage": (
            force_watch_baseline_complete / n if n else None
        ),
        "forceWatchBaselineEvidenceIneligibleN": sum(
            baseline_ineligibility_counts.values()
        ),
        "forceWatchBaselineEvidenceIneligibilityCounts": dict(
            sorted(baseline_ineligibility_counts.items())
        ),
        "delayedOutcomeCoverageAmongHypotheticalEntries": (
            delayed_complete / hypothetical_entries if hypothetical_entries else None
        ),
        "policyPathEvaluableN": policy_path_evaluable,
        "policyPathCensoredN": policy_path_censored,
        "policyPathPendingN": policy_path_pending,
        "policyPathOutcomeCoverage": (
            policy_path_evaluable / n if n else None
        ),
        "prePolicyPassPathEvaluableN": pre_policy_pass_path_evaluable,
        "prePolicyPassPathCensoredN": pre_policy_pass_path_censored,
        "prePolicyPassPathPendingN": pre_policy_pass_path_pending,
        "prePolicyPassPathOutcomeCoverage": (
            pre_policy_pass_path_evaluable / n if n else None
        ),
        "winnerMissedBeforeReleaseN": missed_winners,
        "winnerMissedBeforeReleaseEvaluableN": missed_winner_evaluable,
        "winnerMissedBeforeReleaseRate": _rate(
            missed_winners, missed_winner_evaluable
        ),
        "mfe3SacrificeRate": (
            mfe3_sacrifices / evaluable_original_mfe3
            if evaluable_original_mfe3 else None
        ),
        "mfe3SacrificeEvaluableWinnerN": evaluable_original_mfe3,
        "watchDurationMinutes": median(durations) if durations else None,
        "timeToHypotheticalEntryMinutes": (
            median(times_to_entry) if times_to_entry else None
        ),
        "postReleaseWaitMinutes": (
            median(post_release_waits) if post_release_waits else None
        ),
    }


def reject_endpoint(
    class_rows: Iterable[Mapping[str, Any]],
    comparator_rows: Iterable[Mapping[str, Any]],
    *,
    sacrifice_capture_universe: bool = False,
) -> dict[str, Any]:
    """Compare a proposed REJECT class's original entry to a frozen comparator."""

    target = list(class_rows)
    comparator = list(comparator_rows)

    class_axes = _axis_summary(
        _outcome(row, "originalEntryOutcome") for row in target
    )
    comparator_axes = _axis_summary(
        _outcome(row, "originalEntryOutcome") for row in comparator
    )
    class_rate = class_axes["tp3FirstRate"]
    comparator_rate = comparator_axes["tp3FirstRate"]
    effect = (
        100.0 * (comparator_rate - class_rate)
        if class_rate is not None and comparator_rate is not None
        else None
    )
    result = {
        "classN": len(target),
        "decisiveN": class_axes["decisiveN"],
        "comparatorN": len(comparator),
        "comparatorDecisiveN": comparator_axes["decisiveN"],
        "primaryEffectPctPoints": effect,
        **_prefixed_axis_metrics("class", class_axes),
        **_prefixed_axis_metrics("comparator", comparator_axes),
        "classOutcomeCoverage": (
            class_axes["completeN"] / len(target) if target else None
        ),
        "comparatorOutcomeCoverage": (
            comparator_axes["completeN"] / len(comparator) if comparator else None
        ),
        "classGoodCompositionN": class_axes["goodN"],
        "classGoodCompositionDenominatorCompleteN": class_axes["completeN"],
        "classGoodCompositionRate": _rate(
            class_axes["goodN"], class_axes["completeN"]
        ),
        "classBadCompositionN": class_axes["badN"],
        "classBadCompositionDenominatorCompleteN": class_axes["completeN"],
        "classBadCompositionRate": _rate(
            class_axes["badN"], class_axes["completeN"]
        ),
    }
    if not sacrifice_capture_universe:
        result["sacrificeCaptureUniverseStatus"] = "NOT_APPLICABLE_DISJOINT_OR_CONTEXTUAL_COMPARATOR"
        return result

    def identity(row: Mapping[str, Any]) -> tuple[Any, ...]:
        for field in (
            "policyEpisodeId", "marketEpisodeId", "candidateObservationId"
        ):
            if row.get(field) is not None:
                return (field, str(row[field]))
        return (
            "symbolTime",
            str(row.get("symbol")),
            int(row.get("signalTimeMs") or 0),
        )

    class_identities = {identity(row) for row in target}
    comparator_identities = {identity(row) for row in comparator}
    if not class_identities.issubset(comparator_identities):
        raise ValueError(
            "sacrifice/capture comparator must be a frozen superset universe"
        )
    result.update({
        "sacrificeCaptureUniverseStatus": "FROZEN_SUPERSET_UNIVERSE",
        "tp3GoodSacrificeN": class_axes["tp3FirstN"],
        "tp3GoodSacrificeFrozenComparatorN": comparator_axes["tp3FirstN"],
        "tp3GoodSacrificeRate": _rate(
            class_axes["tp3FirstN"], comparator_axes["tp3FirstN"]
        ),
        "mfeGe1GoodSacrificeN": class_axes["mfeGe1N"],
        "mfeGe1GoodSacrificeFrozenComparatorN": comparator_axes["mfeGe1N"],
        "mfeGe1GoodSacrificeRate": _rate(
            class_axes["mfeGe1N"], comparator_axes["mfeGe1N"]
        ),
        "mfeGe3GoodSacrificeN": class_axes["mfeGe3N"],
        "mfeGe3GoodSacrificeFrozenComparatorN": comparator_axes["mfeGe3N"],
        "mfeGe3GoodSacrificeRate": _rate(
            class_axes["mfeGe3N"], comparator_axes["mfeGe3N"]
        ),
        "sl3BadCaptureN": class_axes["sl3FirstN"],
        "sl3BadCaptureFrozenComparatorN": comparator_axes["sl3FirstN"],
        "sl3BadCaptureRate": _rate(
            class_axes["sl3FirstN"], comparator_axes["sl3FirstN"]
        ),
        "maeLeNeg5BadCaptureN": class_axes["maeLeNeg5N"],
        "maeLeNeg5BadCaptureFrozenComparatorN": comparator_axes["maeLeNeg5N"],
        "maeLeNeg5BadCaptureRate": _rate(
            class_axes["maeLeNeg5N"], comparator_axes["maeLeNeg5N"]
        ),
        "maeLeNeg10BadCaptureN": class_axes["maeLeNeg10N"],
        "maeLeNeg10BadCaptureFrozenComparatorN": comparator_axes["maeLeNeg10N"],
        "maeLeNeg10BadCaptureRate": _rate(
            class_axes["maeLeNeg10N"], comparator_axes["maeLeNeg10N"]
        ),
    })
    return result


def symbol_day(row: Mapping[str, Any]) -> str:
    if row.get("symbolDay"):
        return str(row["symbolDay"])
    time_ms = row.get("signalTimeMs", row.get("timeMs"))
    if time_ms is None:
        raise ValueError("symbolDay or signalTimeMs is required")
    day = datetime.fromtimestamp(int(time_ms) / 1000.0, tz=timezone.utc).date().isoformat()
    return f"{row.get('symbol', 'UNKNOWN')}:{day}"


def _clusters(
    rows: Sequence[Mapping[str, Any]], cluster_key: str | Callable[[Mapping[str, Any]], str]
) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        if callable(cluster_key):
            key = str(cluster_key(row))
        else:
            if cluster_key not in row:
                raise ValueError(f"missing cluster key {cluster_key}")
            key = str(row[cluster_key])
        grouped[key].append(row)
    return dict(grouped)


def _percentile(values: Sequence[float], quantile: float) -> float:
    if not values:
        raise ValueError("cannot take percentile of empty values")
    ordered = sorted(values)
    position = (len(ordered) - 1) * quantile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def cluster_bootstrap(
    rows: Iterable[Mapping[str, Any]],
    statistic: Callable[[Sequence[Mapping[str, Any]]], float | None],
    *,
    cluster_key: str | Callable[[Mapping[str, Any]], str] = "symbol",
    iterations: int = DEFAULT_BOOTSTRAP_ITERATIONS,
    confidence: float = 0.95,
    seed: int = 17,
) -> dict[str, Any]:
    """Resample whole symbol (or symbol-day) clusters with replacement."""

    data = list(rows)
    if iterations <= 0 or not 0.5 < confidence < 1.0:
        raise ValueError("iterations and confidence are invalid")
    grouped = _clusters(data, cluster_key)
    keys = sorted(grouped)
    if not keys:
        return {
            "pointEstimate": None,
            "lowerConfidenceBound": None,
            "upperConfidenceBound": None,
            "clusterN": 0,
            "iterations": iterations,
        }
    point = statistic(data)
    rng = random.Random(seed)
    samples: list[float] = []
    for _ in range(iterations):
        sampled: list[Mapping[str, Any]] = []
        for _cluster_index in range(len(keys)):
            sampled.extend(grouped[rng.choice(keys)])
        estimate = statistic(sampled)
        if estimate is not None and isfinite(float(estimate)):
            samples.append(float(estimate))
    alpha = 1.0 - confidence
    return {
        "pointEstimate": None if point is None else float(point),
        "lowerConfidenceBound": _percentile(samples, alpha / 2.0) if samples else None,
        "upperConfidenceBound": _percentile(samples, 1.0 - alpha / 2.0) if samples else None,
        "oneSidedLowerBound": _percentile(samples, alpha) if samples else None,
        "oneSidedUpperBound": _percentile(samples, confidence) if samples else None,
        "clusterN": len(keys),
        "iterations": iterations,
        "validIterations": len(samples),
    }


def force_watch_cluster_validation(
    rows: Iterable[Mapping[str, Any]],
    *,
    iterations: int = DEFAULT_BOOTSTRAP_ITERATIONS,
    seed: int = 17,
) -> dict[str, Any]:
    """Run primary symbol bootstrap plus required symbol-day sensitivity."""

    data = list(rows)

    def statistic(sample: Sequence[Mapping[str, Any]]) -> float | None:
        return paired_force_watch_endpoint(sample)["primaryEffectPctPoints"]

    return {
        "symbolCluster": cluster_bootstrap(
            data, statistic, cluster_key="symbol", iterations=iterations, seed=seed
        ),
        "symbolDaySensitivity": cluster_bootstrap(
            data,
            statistic,
            cluster_key=symbol_day,
            iterations=iterations,
            seed=seed + 1,
        ),
    }


def reject_cluster_validation(
    class_rows: Iterable[Mapping[str, Any]],
    comparator_rows: Iterable[Mapping[str, Any]],
    *,
    iterations: int = DEFAULT_BOOTSTRAP_ITERATIONS,
    seed: int = 41,
) -> dict[str, Any]:
    """Bootstrap a REJECT contrast while resampling complete symbol clusters.

    Class and comparator rows are tagged then pooled before clustering.  A
    sampled symbol therefore contributes every lifecycle from both arms rather
    than being independently redrawn into each arm.
    """

    tagged = [dict(row, _validationArm="CLASS") for row in class_rows]
    tagged.extend(dict(row, _validationArm="COMPARATOR") for row in comparator_rows)

    def statistic(sample: Sequence[Mapping[str, Any]]) -> float | None:
        metrics = reject_endpoint(
            (row for row in sample if row.get("_validationArm") == "CLASS"),
            (row for row in sample if row.get("_validationArm") == "COMPARATOR"),
        )
        return metrics["primaryEffectPctPoints"]

    return {
        "symbolCluster": cluster_bootstrap(
            tagged, statistic, cluster_key="symbol", iterations=iterations, seed=seed
        ),
        "symbolDaySensitivity": cluster_bootstrap(
            tagged,
            statistic,
            cluster_key=symbol_day,
            iterations=iterations,
            seed=seed + 1,
        ),
    }


def holm_adjust(p_values: Mapping[str, float]) -> dict[str, float]:
    """Return monotone Holm family-wise adjusted p-values."""

    for value in p_values.values():
        if not 0.0 <= float(value) <= 1.0:
            raise ValueError("p-values must be in [0, 1]")
    ordered = sorted(((key, float(value)) for key, value in p_values.items()), key=lambda x: x[1])
    m = len(ordered)
    adjusted: dict[str, float] = {}
    prior = 0.0
    for index, (key, value) in enumerate(ordered):
        current = min(1.0, (m - index) * value)
        prior = max(prior, current)
        adjusted[key] = prior
    return adjusted


def four_day_block_stability(
    blocks: Iterable[Mapping[str, Any]],
    *,
    minimum_decisive_n: int,
    expected_direction: int = 1,
) -> dict[str, Any]:
    """Fail on two adequately-supported temporal direction reversals."""

    if minimum_decisive_n <= 0 or expected_direction not in {-1, 1}:
        raise ValueError("invalid block stability configuration")
    eligible = []
    opposite = []
    for block in blocks:
        decisive = int(block.get("decisiveN", 0))
        effect = block.get("effect")
        if decisive < minimum_decisive_n or effect is None:
            continue
        eligible.append(dict(block))
        if float(effect) * expected_direction < 0:
            opposite.append(dict(block))
    return {
        "minimumDecisiveNPerBlock": minimum_decisive_n,
        "eligibleBlockN": len(eligible),
        "oppositeDirectionBlockN": len(opposite),
        "stable": len(opposite) < 2,
    }


def build_four_day_blocks(
    rows: Iterable[Mapping[str, Any]],
    statistic: Callable[[Sequence[Mapping[str, Any]]], Mapping[str, Any]],
    *,
    time_key: str = "signalTimeMs",
) -> list[dict[str, Any]]:
    grouped: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[int(row[time_key]) // FOUR_DAY_MS].append(row)
    result = []
    for block_id in sorted(grouped):
        metrics = statistic(grouped[block_id])
        result.append(
            {
                "blockId": block_id,
                "effect": metrics.get("primaryEffectPctPoints"),
                "decisiveN": metrics.get(
                    "pairedDecisiveN", metrics.get("decisiveN", 0)
                ),
            }
        )
    return result


def build_reject_four_day_blocks(
    class_rows: Iterable[Mapping[str, Any]],
    comparator_rows: Iterable[Mapping[str, Any]],
    *,
    time_key: str = "signalTimeMs",
) -> list[dict[str, Any]]:
    """Build temporally matched class/comparator blocks for REJECT evidence."""

    grouped_class: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    grouped_comparator: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    for row in class_rows:
        grouped_class[int(row[time_key]) // FOUR_DAY_MS].append(row)
    for row in comparator_rows:
        grouped_comparator[int(row[time_key]) // FOUR_DAY_MS].append(row)
    output = []
    for block_id in sorted(set(grouped_class) | set(grouped_comparator)):
        metrics = reject_endpoint(
            grouped_class.get(block_id, []), grouped_comparator.get(block_id, [])
        )
        # Both arms must be decisive for a direction comparison.  The smaller
        # support is the conservative deterministic block N.
        decisive_n = min(
            int(metrics.get("decisiveN") or 0),
            int(metrics.get("comparatorDecisiveN") or 0),
        )
        output.append({
            "blockId": block_id,
            "effect": metrics.get("primaryEffectPctPoints"),
            "decisiveN": decisive_n,
            "classDecisiveN": metrics.get("decisiveN"),
            "comparatorDecisiveN": metrics.get("comparatorDecisiveN"),
        })
    return output


@dataclass(frozen=True)
class EvidenceRequirements:
    required_decisive_n: int
    required_unique_symbol_n: int
    required_unique_symbol_day_n: int
    required_comparator_decisive_n: int | None = None
    required_comparator_unique_symbol_n: int | None = None
    required_comparator_unique_symbol_day_n: int | None = None
    family_alpha: float = 0.05
    power: float = 0.80
    mde_percentage_points: float = 5.0
    minimum_decisive_n_per_four_day_block: int = (
        DEFAULT_MINIMUM_DECISIVE_N_PER_FOUR_DAY_BLOCK
    )

    def __post_init__(self) -> None:
        if min(
            self.required_decisive_n,
            self.required_unique_symbol_n,
            self.required_unique_symbol_day_n,
        ) <= 0:
            raise ValueError("all frozen evidence counts must be positive")
        comparator_values = (
            self.required_comparator_decisive_n,
            self.required_comparator_unique_symbol_n,
            self.required_comparator_unique_symbol_day_n,
        )
        if any(value is not None and value <= 0 for value in comparator_values):
            raise ValueError("comparator evidence counts must be positive")
        if not 0 < self.family_alpha < 1 or not 0 < self.power < 1:
            raise ValueError("alpha and power must be in (0, 1)")
        if self.mde_percentage_points <= 0:
            raise ValueError("MDE must be positive")
        if self.minimum_decisive_n_per_four_day_block <= 0:
            raise ValueError("four-day block decisive N must be positive")


def evidence_sample_counts(rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """Return separately frozen lifecycle, symbol, and symbol-day support."""

    data = list(rows)
    return {
        "classN": len(data),
        "uniqueSymbolN": len({str(row.get("symbol")) for row in data}),
        "uniqueSymbolDayN": len({symbol_day(row) for row in data}),
    }


def evaluate_evidence_gate(
    *,
    metrics: Mapping[str, Any] | None,
    requirements: EvidenceRequirements | None,
    validation_context: str,
    adjusted_p_value: float | None,
    one_sided_lower_bound: float | None,
    unique_symbol_n: int | None,
    unique_symbol_day_n: int | None,
    comparator_unique_symbol_n: int | None = None,
    comparator_unique_symbol_day_n: int | None = None,
    block_stability: Mapping[str, Any] | None,
    frozen_guardrails: Mapping[str, Mapping[str, float]] | None,
    gate_version: str | None,
) -> dict[str, Any]:
    """Apply a fully specified gate; missing evidence always remains NOT_PASSED."""

    reasons: list[str] = []
    if not metrics:
        reasons.append("MISSING_METRICS")
    if requirements is None:
        reasons.append("MISSING_FROZEN_POWER_REQUIREMENTS")
    if not gate_version:
        reasons.append("MISSING_GATE_VERSION")
    required_coverage = minimum_outcome_coverage(validation_context)
    coverage = None
    if metrics:
        coverage = metrics.get("outcomeCoverage")
        if coverage is None and "pairedDecisiveN" in metrics:
            paired_coverages = (
                metrics.get("forceWatchBaselineOutcomeCoverage"),
                metrics.get("policyPathOutcomeCoverage"),
                metrics.get("prePolicyPassPathOutcomeCoverage"),
                metrics.get("delayedOutcomeCoverageAmongHypotheticalEntries",
                            metrics.get("delayedOutcomeCoverageAmongReleased")),
            )
            if all(value is not None for value in paired_coverages):
                coverage = min(float(value) for value in paired_coverages)
        if coverage is None and "decisiveN" in metrics:
            comparison_coverages = (
                metrics.get("classOutcomeCoverage"),
                metrics.get("comparatorOutcomeCoverage"),
            )
            if all(value is not None for value in comparison_coverages):
                coverage = min(float(value) for value in comparison_coverages)
    if coverage is None or float(coverage) < required_coverage:
        reasons.append("INSUFFICIENT_OUTCOME_COVERAGE")
    decisive = None if not metrics else metrics.get(
        "pairedDecisiveN", metrics.get("decisiveN")
    )
    if requirements is not None:
        if decisive is None or int(decisive) < requirements.required_decisive_n:
            reasons.append("INSUFFICIENT_DECISIVE_N")
        if unique_symbol_n is None or unique_symbol_n < requirements.required_unique_symbol_n:
            reasons.append("INSUFFICIENT_UNIQUE_SYMBOL_N")
        if unique_symbol_day_n is None or unique_symbol_day_n < requirements.required_unique_symbol_day_n:
            reasons.append("INSUFFICIENT_UNIQUE_SYMBOL_DAY_N")
        is_reject_contrast = bool(
            metrics and "comparatorDecisiveN" in metrics
        )
        if is_reject_contrast:
            comparator_requirements = (
                requirements.required_comparator_decisive_n,
                requirements.required_comparator_unique_symbol_n,
                requirements.required_comparator_unique_symbol_day_n,
            )
            if any(value is None for value in comparator_requirements):
                reasons.append("MISSING_FROZEN_COMPARATOR_POWER_REQUIREMENTS")
            else:
                if int(metrics.get("comparatorDecisiveN") or 0) < int(
                    requirements.required_comparator_decisive_n
                ):
                    reasons.append("INSUFFICIENT_COMPARATOR_DECISIVE_N")
                if (
                    comparator_unique_symbol_n is None
                    or comparator_unique_symbol_n
                    < int(requirements.required_comparator_unique_symbol_n)
                ):
                    reasons.append("INSUFFICIENT_COMPARATOR_UNIQUE_SYMBOL_N")
                if (
                    comparator_unique_symbol_day_n is None
                    or comparator_unique_symbol_day_n
                    < int(requirements.required_comparator_unique_symbol_day_n)
                ):
                    reasons.append(
                        "INSUFFICIENT_COMPARATOR_UNIQUE_SYMBOL_DAY_N"
                    )
        if adjusted_p_value is None or adjusted_p_value > requirements.family_alpha:
            reasons.append("HOLM_ADJUSTED_SIGNIFICANCE_NOT_MET")
    if one_sided_lower_bound is None or one_sided_lower_bound <= 0:
        reasons.append("PRIMARY_EFFECT_LOWER_BOUND_NOT_POSITIVE")
    if not block_stability or not bool(block_stability.get("stable")):
        reasons.append("TEMPORAL_BLOCK_STABILITY_NOT_MET")
    if not frozen_guardrails:
        reasons.append("MISSING_FROZEN_GUARDRAILS")
    elif metrics:
        for name, rule in frozen_guardrails.items():
            value = metrics.get(name)
            if value is None:
                reasons.append(f"GUARDRAIL_MISSING:{name}")
                continue
            if "min" in rule and float(value) < float(rule["min"]):
                reasons.append(f"GUARDRAIL_MIN_FAILED:{name}")
            if "max" in rule and float(value) > float(rule["max"]):
                reasons.append(f"GUARDRAIL_MAX_FAILED:{name}")
    return {
        "evidenceGateStatus": "PASSED" if not reasons else "NOT_PASSED",
        "evidenceGateVersion": gate_version,
        "validationContext": validation_context,
        "requiredOutcomeCoverage": required_coverage,
        "reasons": reasons,
    }


def can_ramp_canary(
    *,
    elapsed_hours: float,
    minimum_hours: float,
    applicable_candidate_n: int,
    minimum_applicable_candidate_n: int,
    evaluable_outcome_n: int,
    minimum_evaluable_outcome_n: int,
) -> bool:
    """Canary ramps require wall clock, applicable N, and evaluable outcome N."""

    return (
        elapsed_hours >= minimum_hours
        and applicable_candidate_n >= minimum_applicable_candidate_n
        and evaluable_outcome_n >= minimum_evaluable_outcome_n
    )


def empirical_paired_cluster_power(
    cluster_differences: Mapping[str, Sequence[float]],
    *,
    required_unique_cluster_n: int,
    mde: float = 0.05,
    simulations: int = 5_000,
    alpha: float = 0.05,
    seed: int = 29,
) -> float:
    """Estimate paired power while preserving pilot within-cluster episodes.

    Pilot cluster means are centered and shifted to the frozen MDE, then whole
    clusters are resampled.  This avoids treating repeated symbol episodes as
    independent Bernoulli observations.
    """

    if required_unique_cluster_n < 2 or simulations <= 0 or not 0 < alpha < 0.5:
        raise ValueError("invalid power simulation configuration")
    pilot_means = [mean(values) for values in cluster_differences.values() if values]
    if len(pilot_means) < 2:
        raise ValueError("at least two non-empty pilot clusters are required")
    centered = [value - mean(pilot_means) + mde for value in pilot_means]
    # One-sided normal critical value for the frozen default alpha=.05.  The
    # narrow alpha range is intentional; callers should freeze alpha before data.
    critical = NormalDist().inv_cdf(1.0 - alpha)
    rng = random.Random(seed)
    successes = 0
    for _ in range(simulations):
        sample = [rng.choice(centered) for _ in range(required_unique_cluster_n)]
        standard_error = stdev(sample) / sqrt(len(sample)) if len(set(sample)) > 1 else 0.0
        lower = mean(sample) - critical * standard_error
        successes += lower > 0
    return successes / simulations
