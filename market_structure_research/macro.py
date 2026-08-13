from __future__ import annotations

from collections.abc import Mapping, Sequence
from statistics import median
from typing import Any

from market_structure.config import TimeframeConfig
from market_structure.indicators import atr_sma
from market_structure.models import Candle, Pivot, PivotKind
from market_structure.pivots import detect_pivots

from .models import MacroReference


DAY_MS = 86_400_000
MACRO_CONFIG = TimeframeConfig(
    required_history_bars=1,
    atr_period=14,
    pivot_left=2,
    pivot_right=2,
    zone_half_width_atr=0.10,
    merge_distance_atr=0.25,
    reaction_min_atr=0.50,
)


def _overlaps(candle: Candle, low: float, high: float) -> bool:
    return candle.high >= low and candle.low <= high


def _pivot_groups(pivots: Sequence[Pivot]) -> list[list[Pivot]]:
    """Cluster confirmed same-role anchors without importing local S/R state."""

    groups: list[list[Pivot]] = []
    for pivot in pivots:
        role = "RESISTANCE" if pivot.kind is PivotKind.HIGH else "SUPPORT"
        candidates: list[tuple[float, list[Pivot]]] = []
        for group in groups:
            group_role = "RESISTANCE" if group[0].kind is PivotKind.HIGH else "SUPPORT"
            if role != group_role:
                continue
            center = float(median(item.price for item in group))
            scale = max(
                float(median(item.atr_at_confirmation for item in group)),
                pivot.atr_at_confirmation,
            )
            distance = abs(center - pivot.price)
            if distance <= MACRO_CONFIG.merge_distance_atr * scale:
                candidates.append((distance, group))
        if candidates:
            min(candidates, key=lambda item: (item[0], item[1][0].pivot_time_ms))[1].append(pivot)
        else:
            groups.append([pivot])
    return groups


def _interaction_evidence(
    candles: Sequence[Candle],
    *,
    interval_ms: int,
    low: float,
    high: float,
    origin_role: str,
    first_formed_at_ms: int,
    reference_atr: float,
) -> dict[str, Any]:
    relevant = [
        (index, candle) for index, candle in enumerate(candles)
        # The confirmation candle only makes the reference available at its
        # close. Its own overlap cannot be a causal post-formation touch.
        if candle.close_time_ms + 1 > first_formed_at_ms
    ]
    touches: list[tuple[int, Candle]] = []
    touch_episodes: list[tuple[int, int]] = []
    episode_start: int | None = None
    last_inside_index: int | None = None
    previous_inside = False
    previous_index: int | None = None
    rejection = False
    for index, candle in relevant:
        if (
            previous_index is not None
            and candle.open_time_ms - candles[previous_index].open_time_ms
            != interval_ms
        ):
            if (
                previous_inside and episode_start is not None
                and last_inside_index is not None
            ):
                touch_episodes.append((episode_start, last_inside_index))
            previous_inside = False
            episode_start = None
            last_inside_index = None
        inside = _overlaps(candle, low, high)
        if inside:
            touches.append((index, candle))
            if not previous_inside:
                episode_start = index
            last_inside_index = index
            if origin_role == "RESISTANCE" and candle.close < low:
                rejection = True
            if origin_role == "SUPPORT" and candle.close > high:
                rejection = True
        elif previous_inside and episode_start is not None and last_inside_index is not None:
            touch_episodes.append((episode_start, last_inside_index))
            episode_start = None
            last_inside_index = None
        previous_inside = inside
        previous_index = index
    if episode_start is not None and last_inside_index is not None:
        touch_episodes.append((episode_start, last_inside_index))

    crossed_indexes = [
        index for index, candle in relevant
        if (
            origin_role == "RESISTANCE" and candle.close > high
        ) or (
            origin_role == "SUPPORT" and candle.close < low
        )
    ]
    first_cross = crossed_indexes[0] if crossed_indexes else None
    new_role = "SUPPORT" if origin_role == "RESISTANCE" else "RESISTANCE"
    reaction_count_by_role = {"SUPPORT": 0, "RESISTANCE": 0}
    reaction_records: list[dict[str, Any]] = []
    for episode_position, (episode_start_index, episode_end) in enumerate(
        touch_episodes
    ):
        # The episode containing the first cross is the transition itself, not
        # a later retest/reaction in either role.
        if (
            first_cross is not None
            and episode_start_index <= first_cross <= episode_end
        ):
            continue
        episode_role = (
            new_role
            if first_cross is not None and episode_start_index > first_cross
            else origin_role
        )
        next_touch_start = (
            touch_episodes[episode_position + 1][0]
            if episode_position + 1 < len(touch_episodes)
            else len(candles)
        )
        reaction_stop = min(len(candles), episode_end + 7, next_touch_start)
        if first_cross is not None and episode_end < first_cross:
            reaction_stop = min(reaction_stop, first_cross)
        previous_index = episode_end
        for reaction_index in range(episode_end + 1, reaction_stop):
            candle = candles[reaction_index]
            if (
                candle.open_time_ms - candles[previous_index].open_time_ms
                != interval_ms
            ):
                break
            previous_index = reaction_index
            reacted = (
                episode_role == "RESISTANCE"
                and high - candle.low
                >= MACRO_CONFIG.reaction_min_atr * reference_atr
            ) or (
                episode_role == "SUPPORT"
                and candle.high - low
                >= MACRO_CONFIG.reaction_min_atr * reference_atr
            )
            if reacted:
                reaction_count_by_role[episode_role] += 1
                reaction_records.append({
                    "episodeStartIndex": episode_start_index,
                    "role": episode_role,
                    "reactionIndex": reaction_index,
                    "reactionAtMs": candle.close_time_ms + 1,
                })
                break
    reaction_count = sum(reaction_count_by_role.values())
    validated_flip_at = None
    flip_retested_at = None
    if first_cross is not None:
        later_touch_episodes = [
            (episode_start_index, episode_end_index)
            for episode_start_index, episode_end_index in touch_episodes
            if episode_start_index > first_cross
        ]
        for episode_start_index, episode_end_index in later_touch_episodes:
            if flip_retested_at is None:
                flip_retested_at = (
                    candles[episode_start_index].close_time_ms + 1
                )
            validated_reaction = next(
                (
                    item for item in reaction_records
                    if item["episodeStartIndex"] == episode_start_index
                    and item["role"] == new_role
                ),
                None,
            )
            if validated_reaction is not None:
                validated_flip_at = validated_reaction["reactionAtMs"]
            if validated_flip_at is not None:
                break
    reference_role = (
        ("SUPPORT" if origin_role == "RESISTANCE" else "RESISTANCE")
        if validated_flip_at is not None
        else origin_role
    )
    return {
        "referenceRole": reference_role,
        "lastInteractedAtMs": (
            max(candle.close_time_ms + 1 for _, candle in touches) if touches else None
        ),
        "touchCount": len(touch_episodes),
        "reactionCount": reaction_count,
        "reactionCountByRole": reaction_count_by_role,
        "roleFlipCount": 1 if validated_flip_at is not None else 0,
        "roleFlipRetestedAtMs": flip_retested_at,
        "roleFlipRetested": flip_retested_at is not None,
        "validatedRoleFlipAtMs": validated_flip_at,
        "historicalRejection": rejection,
        "historicalReaction": reaction_count > 0,
        "retest": len(touch_episodes) >= 2,
        "roleFlip": validated_flip_at is not None,
    }


def build_macro_structure_registry(
    candles_by_timeframe: Mapping[str, Sequence[Candle]],
    *,
    analysis_time_ms: int,
) -> dict[str, Any]:
    references: list[MacroReference] = []
    reference_atr_by_timeframe: dict[str, float | None] = {}
    for timeframe in ("1h", "4h"):
        candles = tuple(candles_by_timeframe.get(timeframe, ()))
        reference_atr_by_timeframe[timeframe] = atr_sma(candles, MACRO_CONFIG.atr_period)
        pivots = detect_pivots(
            candles,
            timeframe=timeframe,
            config=MACRO_CONFIG,
            analysis_time_ms=analysis_time_ms,
        )
        for group in _pivot_groups(pivots):
            origin_role = "RESISTANCE" if group[0].kind is PivotKind.HIGH else "SUPPORT"
            center = float(median(item.price for item in group))
            reference_atr = float(median(item.atr_at_confirmation for item in group))
            half = reference_atr * MACRO_CONFIG.zone_half_width_atr
            low, high = center - half, center + half
            first_formed = min(item.confirmed_at_ms for item in group)
            interactions = _interaction_evidence(
                candles,
                interval_ms=(60 * 60_000 if timeframe == "1h" else 4 * 60 * 60_000),
                low=low,
                high=high,
                origin_role=origin_role,
                first_formed_at_ms=first_formed,
                reference_atr=reference_atr,
            )
            qualifier = (
                f"CONFIRMED_{timeframe.upper()}_SWING_HIGH"
                if origin_role == "RESISTANCE"
                else f"CONFIRMED_{timeframe.upper()}_SWING_LOW"
            )
            reasons = [qualifier]
            if any(item.is_previous_20_extreme is True for item in group):
                reasons.append(
                    f"{timeframe.upper()}_RANGE_HIGH"
                    if origin_role == "RESISTANCE"
                    else f"{timeframe.upper()}_RANGE_LOW"
                )
            if interactions["roleFlip"]:
                reasons.append("VALIDATED_ROLE_FLIP_ZONE")
            if interactions["reactionCount"] >= 2:
                reasons.append("MULTIPLE_REACTIONS")

            confirmation_indexes = {item.confirmation_index for item in group}
            displacement = any(
                abs(candles[index].close - candles[index].open)
                >= next(
                    item.atr_at_confirmation
                    for item in group if item.confirmation_index == index
                )
                for index in confirmation_indexes
            )
            last_interaction = interactions["lastInteractedAtMs"]
            evidence = {
                "confirmedSwing": True,
                "rangeBoundary": any(item.is_previous_20_extreme is True for item in group),
                "rejection": interactions["historicalRejection"],
                "reaction": interactions["historicalReaction"],
                "retest": interactions["retest"],
                "roleFlip": interactions["roleFlip"],
                "displacement1h": displacement if timeframe == "1h" else None,
                "displacement4h": displacement if timeframe == "4h" else None,
                # V0 keeps macro FVG evidence isolated and disabled until its
                # separate reliability contract is frozen.
                "macroFvgEvidenceAvailable": False,
                "unmitigatedFvg1h": None,
                "unmitigatedFvg4h": None,
                "touchCount": interactions["touchCount"],
                "reactionCount": interactions["reactionCount"],
                "reactionCountByRole": interactions[
                    "reactionCountByRole"
                ],
                "roleFlipCount": interactions["roleFlipCount"],
                "roleFlipRetested": interactions["roleFlipRetested"],
                "roleFlipRetestedAtMs": interactions["roleFlipRetestedAtMs"],
                "sourcePivotCount": len(group),
                "sourcePivotIds": [item.pivot_id for item in group],
                "originRole": origin_role,
                "validatedRoleFlipAtMs": interactions["validatedRoleFlipAtMs"],
            }
            references.append(MacroReference(
                reference_id=(
                    f"macro:{timeframe}:{'R' if origin_role == 'RESISTANCE' else 'S'}:"
                    f"{min(item.pivot_time_ms for item in group)}"
                ),
                zone_low=low,
                zone_high=high,
                center=center,
                source_timeframe=timeframe,
                reference_role=interactions["referenceRole"],
                first_formed_at_ms=first_formed,
                last_interacted_at_ms=last_interaction,
                age_days=max(0.0, (analysis_time_ms - first_formed) / DAY_MS),
                last_interaction_age_days=(
                    None
                    if last_interaction is None
                    else max(0.0, (analysis_time_ms - last_interaction) / DAY_MS)
                ),
                macro_qualification_reasons=reasons,
                evidence=evidence,
            ))

    ordered = sorted(
        references,
        key=lambda item: (
            item.first_formed_at_ms,
            0 if item.source_timeframe == "1h" else 1,
            item.reference_id,
        ),
    )
    return {
        "registryPolicy": "STRUCTURAL_ANCHORS_WITH_RAW_EVIDENCE_NO_SCORE_V0",
        "actionable": False,
        "researchOnly": True,
        "referenceAtrByTimeframe": reference_atr_by_timeframe,
        "references": [item.to_dict() for item in ordered],
        "referenceCount": len(ordered),
        "macroFvgEvidencePolicy": "PERSIST_SEPARATELY_WHEN_RELIABLE_DISABLED_V0",
    }


def _distance(entry_price: float, reference: Mapping[str, Any], atr: float | None) -> tuple[float, float | None]:
    low, high = float(reference["zoneLow"]), float(reference["zoneHigh"])
    if low <= entry_price <= high:
        absolute = 0.0
    elif entry_price < low:
        absolute = low - entry_price
    else:
        absolute = entry_price - high
    return absolute / entry_price * 100.0, (
        None if atr is None or atr <= 0 else absolute / atr
    )


def _nearest_payload(
    references: Sequence[Mapping[str, Any]],
    *,
    entry_price: float,
    atr_by_timeframe: Mapping[str, float | None],
) -> dict[str, Any] | None:
    if not references:
        return None
    decorated = []
    for reference in references:
        atr = atr_by_timeframe.get(str(reference["sourceTimeframe"]))
        distance_pct, distance_atr = _distance(entry_price, reference, atr)
        decorated.append((distance_pct, str(reference["referenceId"]), reference, distance_atr))
    distance_pct, _, reference, distance_atr = min(decorated, key=lambda item: (item[0], item[1]))
    return {
        "referenceId": reference["referenceId"],
        "zoneLow": reference["zoneLow"],
        "zoneHigh": reference["zoneHigh"],
        "center": reference["center"],
        "distancePct": distance_pct,
        "distanceAtr": distance_atr,
        "sourceTimeframe": reference["sourceTimeframe"],
        "firstFormedAtMs": reference["firstFormedAtMs"],
        "lastInteractedAtMs": reference["lastInteractedAtMs"],
        "ageDays": reference["ageDays"],
        "lastInteractionAgeDays": reference["lastInteractionAgeDays"],
        "qualificationReasons": list(reference["macroQualificationReasons"]),
        "actionable": False,
        "researchOnly": True,
    }


def build_macro_target_context(
    registry: Mapping[str, Any],
    *,
    entry_price: float,
    historical_price_coverage: Mapping[str, Any],
) -> dict[str, Any]:
    references = [
        item for item in registry.get("references", [])
        if isinstance(item, Mapping)
    ]
    atr_by_timeframe = registry.get("referenceAtrByTimeframe", {})
    targets: dict[str, Any] = {}
    for pct in (1, 2, 3, 5):
        target_price = entry_price * (1.0 + pct / 100.0)
        intersecting = [
            item for item in references
            if float(item["zoneHigh"]) >= entry_price
            and float(item["zoneLow"]) <= target_price
        ]
        resistances = [
            item for item in intersecting if item.get("referenceRole") == "RESISTANCE"
        ]
        supports = [
            item for item in intersecting if item.get("referenceRole") == "SUPPORT"
        ]
        price_coverage = (
            historical_price_coverage.get("targets", {}).get(f"tp{pct}", {})
        )
        historical_coverage = price_coverage.get("hasOlderPriceCoverage")
        targets[f"tp{pct}"] = {
            "targetPct": float(pct),
            "targetPrice": target_price,
            "historicalPriceCoverage": (
                historical_coverage
                if isinstance(historical_coverage, bool) else None
            ),
            "historicalPriceCoverageObserved": bool(
                price_coverage.get(
                    "hasOlderPriceCoverageObserved",
                    historical_coverage is True,
                )
            ),
            "historicalPriceCoverageAbsenceInterpretable": (
                price_coverage.get("absenceInterpretable")
            ),
            "macroResistanceCount": len(resistances),
            "macroSupportCount": len(supports),
            "nearestMacroResistance": _nearest_payload(
                resistances,
                entry_price=entry_price,
                atr_by_timeframe=atr_by_timeframe,
            ),
            "nearestMacroSupport": _nearest_payload(
                supports,
                entry_price=entry_price,
                atr_by_timeframe=atr_by_timeframe,
            ),
            "macroReferenceExists": bool(intersecting),
            "macroResistanceExists": bool(resistances),
            "macroSupportExists": bool(supports),
            "qualifiedMacroResistanceExists": bool(resistances),
            "qualifiedMacroSupportExists": bool(supports),
            "qualifiedMacroReferenceExists": bool(intersecting),
            "referenceIds": sorted(str(item["referenceId"]) for item in intersecting),
        }
    return {"primaryTarget": "tp3", "targets": targets}
