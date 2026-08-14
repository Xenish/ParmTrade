from __future__ import annotations

import copy
import hashlib
import json
import unittest

from market_structure.role_lifecycle_kernel import (
    GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST,
    GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH,
    GEOMETRIC_SUPPORT_SELECTOR_VERSION,
    ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST,
    ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
    ROLE_LIFECYCLE_STAGES,
    ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST,
    ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH,
    ROLE_EPISODE_ORIGIN_VERSION,
    RoleLifecycleKernel,
    directional_state_resolves_to_role,
    evaluate_role_lifecycle,
    evaluate_snapshot_role_lifecycle,
    zone_state_resolves_to_role,
)
from market_structure_research.role_lifecycle import build_role_lifecycle_context


MINUTE_MS = 60_000


def _event(name: str, at_ms: int) -> dict[str, object]:
    return {"event": name, "confirmedAtMs": at_ms}


def _reaction(
    role: str, touch_at_ms: int, resolved_at_ms: int,
) -> dict[str, object]:
    return {
        "role": role,
        "status": "REACTION_CONFIRMED",
        "touchAtMs": touch_at_ms,
        "resolvedAtMs": resolved_at_ms,
    }


def _zone(
    *,
    zone_id: str = "z",
    timeframe: str = "15m",
    origin_kind: str = "LOW",
    state: str = "ACTIVE_SUPPORT",
    active_role: str | None = "SUPPORT",
    directional_state: str = "SUPPORT",
    low: float = 99.0,
    high: float = 99.5,
    first_confirmed_at_ms: int = 100,
) -> dict[str, object]:
    return {
        "zoneId": zone_id,
        "timeframe": timeframe,
        "originKind": origin_kind,
        "state": state,
        "activeRole": active_role,
        "directionalState": directional_state,
        "low": low,
        "high": high,
        "firstConfirmedAtMs": first_confirmed_at_ms,
        "touchCount": 0,
        "reactionCount": 0,
        "successfulReactionCount": 0,
        "breakCount": 0,
        "reclaimCount": 0,
        "roleFlipCount": 0,
    }


def _new_support_zone(*, zone_id: str = "new", timeframe: str = "15m") -> dict[str, object]:
    zone = _zone(
        zone_id=zone_id,
        timeframe=timeframe,
        origin_kind="HIGH",
        state="FLIPPED_TO_SUPPORT",
        active_role="SUPPORT",
        directional_state="CONTESTED",
    )
    zone["structuralEvents"] = [
        _event("RESISTANCE_TOUCH_STARTED", 200),
        _event("RESISTANCE_BREAK", 300),
        _event("ROLE_FLIPPED_TO_SUPPORT", 400),
        # Formation overlap is intentionally not a later retest.
        _event("SUPPORT_TOUCH_STARTED", 400),
    ]
    zone["reactionHistory"] = []
    return zone


class RoleLifecycleNormalizerTest(unittest.TestCase):
    def test_directional_normalizer_handles_explicit_compatibility_values(self):
        for value in (
            "SUPPORT", "ACTIVE_SUPPORT", "RECLAIMED_SUPPORT",
            "FLIPPED_TO_SUPPORT",
        ):
            self.assertEqual(directional_state_resolves_to_role(value), "SUPPORT")
        for value in (
            "RESISTANCE", "ACTIVE_RESISTANCE", "RECLAIMED_RESISTANCE",
            "FLIPPED_TO_RESISTANCE",
        ):
            self.assertEqual(
                directional_state_resolves_to_role(value), "RESISTANCE"
            )
        for value in ("CONTESTED", "BROKEN", "UNRESOLVED", None):
            self.assertIsNone(directional_state_resolves_to_role(value))

    def test_zone_normalization_is_separate_from_directional_validation(self):
        self.assertEqual(zone_state_resolves_to_role("FLIPPED_TO_SUPPORT"), "SUPPORT")
        zone = _new_support_zone()
        value = evaluate_role_lifecycle(
            zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(value["currentRole"], "SUPPORT")
        self.assertEqual(value["directionalStateResolvedRole"], None)
        self.assertEqual(value["roleResolutionState"], "PENDING_VALIDATION")

    def test_normalized_directional_state_fixes_literal_equality_trap(self):
        zone = _zone(directional_state="RECLAIMED_SUPPORT")
        zone["structuralEvents"] = [
            _event("SUPPORT_TOUCH_STARTED", 200),
            _event("SUPPORT_TOUCH_STARTED", 300),
        ]
        result = evaluate_role_lifecycle(
            zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(result["roleLifecycleStage"], "ESTABLISHED_CURRENT_ROLE")
        self.assertEqual(result["directionalStateResolvedRole"], "SUPPORT")
        self.assertEqual(result["roleResolutionState"], "VALIDATED")


class RoleLifecycleCausalityTest(unittest.TestCase):
    def test_successful_reaction_count_is_presence_aware_and_never_uses_reaction_count(self):
        zone = _zone()
        zone.update({
            "touchCount": 1,
            "reactionCount": 99,
            "successfulReactionCount": 0,
        })
        result = evaluate_role_lifecycle(
            zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(result["successfulReactionCount"], 0)
        self.assertEqual(
            result["successfulReactionCountSource"],
            "EXPLICIT_SUCCESSFUL_REACTION_COUNT",
        )
        self.assertEqual(result["roleLifecycleStage"], "FRESH_UNPROVEN")

    def test_reaction_history_is_causal_source_of_truth_when_present(self):
        zone = _zone()
        zone.update({
            "successfulReactionCount": 9,
            "reactionHistory": [
                _reaction("SUPPORT", 200, 250),
                _reaction("SUPPORT", 800, 1_100),
                {
                    "role": "SUPPORT",
                    "status": "REACTION_FAILED",
                    "touchAtMs": 300,
                    "resolvedAtMs": 350,
                },
            ],
        })
        result = evaluate_role_lifecycle(
            zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(result["successfulReactionCount"], 1)
        self.assertEqual(
            result["successfulReactionCountSource"], "CAUSAL_REACTION_HISTORY"
        )
        self.assertTrue(result["successfulReactionCountMismatch"])
        self.assertEqual(result["futureReactionCountExcluded"], 1)

    def test_future_structural_evidence_cannot_change_stage_or_role(self):
        baseline = _zone()
        baseline["structuralEvents"] = [
            _event("SUPPORT_TOUCH_STARTED", 200),
            _event("SUPPORT_TOUCH_STARTED", 300),
        ]
        future = copy.deepcopy(baseline)
        future["structuralEvents"].extend([
            _event("SUPPORT_BREAK", 2_000),
            _event("ROLE_FLIPPED_TO_RESISTANCE", 2_100),
        ])
        before = evaluate_role_lifecycle(
            baseline, analysis_time_ms=1_000, entry_price=100.0
        )
        after = evaluate_role_lifecycle(
            future, analysis_time_ms=1_000, entry_price=100.0
        )
        for field in (
            "currentRole", "roleLifecycleStage", "contestationState",
            "roleResolutionState", "touchCount", "breakCount", "roleFlipCount",
        ):
            self.assertEqual(after[field], before[field], field)
        self.assertEqual(after["futureStructuralEventCountExcluded"], 2)

    def test_event_order_is_deterministic(self):
        values = [
            _event("SUPPORT_TOUCH_STARTED", 500),
            _event("ROLE_FLIPPED_TO_SUPPORT", 400),
            _event("RESISTANCE_BREAK", 300),
            _event("RESISTANCE_TOUCH_STARTED", 200),
        ]
        first = _new_support_zone()
        first["structuralEvents"] = list(values)
        second = copy.deepcopy(first)
        second["structuralEvents"] = list(reversed(values))
        left = evaluate_role_lifecycle(
            first, analysis_time_ms=1_000, entry_price=100.0
        )
        right = evaluate_role_lifecycle(
            second, analysis_time_ms=1_000, entry_price=100.0
        )
        for field in (
            "currentRole", "previousRole", "currentRoleSinceMs",
            "roleLifecycleStage", "touchCountSinceCurrentRole",
            "touchCountBeforeCurrentRole", "hardInvalidation",
        ):
            self.assertEqual(left[field], right[field], field)

    def test_input_is_not_mutated(self):
        zone = _new_support_zone()
        frozen = copy.deepcopy(zone)
        RoleLifecycleKernel.evaluate(
            zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(zone, frozen)


class RoleLifecycleStageTest(unittest.TestCase):
    def test_new_role_progression_and_exact_historical_predicate(self):
        unconfirmed_zone = _new_support_zone()
        unconfirmed = evaluate_role_lifecycle(
            unconfirmed_zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(unconfirmed["breakCountBeforeCurrentRole"], 1)
        self.assertTrue(unconfirmed["hasHistoricalInteraction"])
        self.assertEqual(
            unconfirmed["roleLifecycleStage"], "NEW_ROLE_UNCONFIRMED"
        )
        self.assertEqual(unconfirmed["touchCountSinceCurrentRole"], 0)

        retested_zone = copy.deepcopy(unconfirmed_zone)
        retested_zone["structuralEvents"].append(
            _event("SUPPORT_TOUCH_STARTED", 500)
        )
        retested = evaluate_role_lifecycle(
            retested_zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(retested["roleLifecycleStage"], "NEW_ROLE_RETESTED")

        confirmed_zone = copy.deepcopy(retested_zone)
        confirmed_zone["directionalState"] = "ACTIVE_SUPPORT"
        confirmed_zone["reactionHistory"] = [_reaction("SUPPORT", 500, 600)]
        confirmed = evaluate_role_lifecycle(
            confirmed_zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(confirmed["roleLifecycleStage"], "NEW_ROLE_CONFIRMED")
        self.assertEqual(confirmed["roleResolutionState"], "VALIDATED")

    def test_heavy_contestation_is_orthogonal_to_stage(self):
        zone = _new_support_zone()
        zone["structuralEvents"] = [
            _event("RESISTANCE_TOUCH_STARTED", 100),
            _event("RESISTANCE_BREAK", 150),
            _event("ROLE_FLIPPED_TO_SUPPORT", 160),
            _event("SUPPORT_BREAK", 200),
            _event("ROLE_FLIPPED_TO_RESISTANCE", 220),
            _event("RESISTANCE_BREAK", 300),
            _event("ROLE_FLIPPED_TO_SUPPORT", 400),
            _event("SUPPORT_TOUCH_STARTED", 400),
            _event("SUPPORT_TOUCH_STARTED", 500),
        ]
        zone["reactionHistory"] = [_reaction("SUPPORT", 500, 600)]
        result = evaluate_role_lifecycle(
            zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(result["roleLifecycleStage"], "NEW_ROLE_CONFIRMED")
        self.assertEqual(result["contestationState"], "HEAVILY_CONTESTED")
        self.assertEqual(result["roleResolutionState"], "PENDING_VALIDATION")

    def test_directional_contested_alone_is_pending_not_heavily_contested(self):
        result = evaluate_role_lifecycle(
            _new_support_zone(), analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(result["contestationState"], "NORMAL")
        self.assertEqual(result["roleResolutionState"], "PENDING_VALIDATION")

    def test_reclaim_clears_causal_break_but_does_not_validate_role(self):
        zone = _zone(
            state="RECLAIMED_SUPPORT",
            active_role="SUPPORT",
            directional_state="UNRESOLVED",
        )
        # Input order is deliberately reversed.  The kernel must order by
        # causal timestamp and interpret the reclaim as the latest resolution.
        zone["structuralEvents"] = [
            _event("SUPPORT_RECLAIM", 400),
            _event("SUPPORT_BREAK", 300),
            _event("SUPPORT_TOUCH_STARTED", 200),
        ]
        result = evaluate_role_lifecycle(
            zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertFalse(result["brokenWithoutReclaim"])
        self.assertFalse(result["hardInvalidation"])
        self.assertEqual(result["currentRole"], "SUPPORT")
        self.assertEqual(result["roleTransitionType"], "SUPPORT_RECLAIM")
        # Stage remains governed by the frozen exact FRESH predicate; reclaim
        # is resolution evidence, not an unlisted implicit stage condition.
        self.assertEqual(result["roleLifecycleStage"], "FRESH_UNPROVEN")
        self.assertEqual(result["roleResolutionState"], "PENDING_VALIDATION")
        self.assertEqual(result["roleEpisodeOrigin"], "RECLAIM")
        self.assertEqual(
            result["roleEpisodeOriginEvidence"],
            "EXPLICIT_CAUSAL_RECLAIM_EVENT",
        )
        self.assertTrue(result["historicalRoleEpisode"])

    def test_episode_origin_separates_fresh_flip_and_continuation(self):
        fresh = evaluate_role_lifecycle(
            _zone(), analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(fresh["roleEpisodeOrigin"], "FRESH_ORIGIN")
        self.assertFalse(fresh["historicalRoleEpisode"])

        flipped = evaluate_role_lifecycle(
            _new_support_zone(), analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(flipped["roleEpisodeOrigin"], "ROLE_FLIP")
        self.assertTrue(flipped["historicalRoleEpisode"])

        continuation_zone = _zone()
        continuation_zone["structuralEvents"] = [
            _event("SUPPORT_TOUCH_STARTED", 200),
            _event("SUPPORT_TOUCH_STARTED", 300),
        ]
        continuation = evaluate_role_lifecycle(
            continuation_zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(
            continuation["roleLifecycleStage"], "ESTABLISHED_CURRENT_ROLE"
        )
        self.assertEqual(continuation["roleEpisodeOrigin"], "CONTINUATION")
        self.assertFalse(continuation["historicalRoleEpisode"])

    def test_same_timestamp_break_reclaim_order_is_explicit_and_deterministic(self):
        zone = _zone(
            state="RECLAIMED_SUPPORT",
            active_role="SUPPORT",
            directional_state="UNRESOLVED",
        )
        zone["structuralEvents"] = [
            _event("SUPPORT_RECLAIM", 300),
            _event("SUPPORT_BREAK", 300),
        ]
        result = evaluate_role_lifecycle(
            zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(result["roleTransitionType"], "SUPPORT_RECLAIM")
        self.assertFalse(result["brokenWithoutReclaim"])
        self.assertEqual(result["roleResolutionState"], "PENDING_VALIDATION")

    def test_broken_without_reclaim_is_failed_but_retains_support_geometry(self):
        zone = _zone(
            state="BROKEN_SUPPORT", active_role=None,
            directional_state="BROKEN", low=99.7, high=99.8,
        )
        zone["structuralEvents"] = [
            _event("SUPPORT_TOUCH_STARTED", 200),
            _event("SUPPORT_BREAK", 300),
        ]
        result = evaluate_role_lifecycle(
            zone, analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(result["currentRole"], "SUPPORT")
        self.assertTrue(result["hardInvalidation"])
        self.assertEqual(result["roleLifecycleStage"], "FAILED_CURRENT_ROLE")
        self.assertEqual(result["roleResolutionState"], "FAILED")
        self.assertTrue(
            result["geometry"]["geometricallyRelevantToDownsideSupport"]
        )


class SignedSupportSelectorTest(unittest.TestCase):
    @staticmethod
    def _snapshot(zones_15m, zones_1h):
        return {"timeframes": {
            "15m": {"supportResistance": {"zones": zones_15m}},
            "1h": {"supportResistance": {"zones": zones_1h}},
        }}

    def test_failed_branch_is_reachable_and_conflict_is_reported(self):
        failed = _zone(
            zone_id="failed-1h", timeframe="1h", state="BROKEN_SUPPORT",
            active_role=None, directional_state="BROKEN", low=99.7, high=99.8,
        )
        failed["structuralEvents"] = [_event("SUPPORT_BREAK", 300)]

        confirmed = _zone(
            zone_id="confirmed-15m", timeframe="15m", low=99.6, high=99.7,
        )
        confirmed["structuralEvents"] = [
            _event("SUPPORT_TOUCH_STARTED", 200),
            _event("SUPPORT_TOUCH_STARTED", 300),
        ]
        confirmed["reactionHistory"] = [_reaction("SUPPORT", 300, 350)]

        wrong_side = _zone(
            zone_id="wrong-side", low=100.1, high=100.2
        )
        result = evaluate_snapshot_role_lifecycle(
            self._snapshot([confirmed, wrong_side], [failed]),
            analysis_time_ms=1_000,
            entry_price=100.0,
        )
        selector = result["selector"]
        self.assertEqual(selector["selectedSupportId"], "failed-1h")
        self.assertEqual(selector["alternateNearestSupportId"], "confirmed-15m")
        self.assertEqual(selector["candidateCount"], 2)
        self.assertTrue(selector["supportContextConflict"])
        self.assertEqual(selector["nearestSupport1hId"], "failed-1h")
        self.assertEqual(selector["nearestSupport15mId"], "confirmed-15m")
        self.assertEqual(
            selector["reachabilityByStage"]["FAILED_CURRENT_ROLE"],
            {"reachableBySelector": True, "N": 1},
        )
        self.assertNotIn("wrong-side", selector["candidateZoneIdsInOrder"])

    def test_inside_zone_and_timeframe_tie_break_prefers_1h(self):
        inside_15m = _zone(
            zone_id="inside-15m", timeframe="15m", low=99.9, high=100.1
        )
        inside_1h = _zone(
            zone_id="inside-1h", timeframe="1h", low=99.8, high=100.2
        )
        result = RoleLifecycleKernel.evaluate_snapshot(
            self._snapshot([inside_15m], [inside_1h]),
            analysis_time_ms=1_000,
            entry_price=100.0,
        )
        selector = result["selector"]
        self.assertEqual(selector["selectedSupportId"], "inside-1h")
        self.assertEqual(
            selector["candidateZoneIdsInOrder"], ["inside-1h", "inside-15m"]
        )
        self.assertEqual(selector["selectedSupport"]["distancePct"], 0.0)
        self.assertTrue(selector["selectedSupport"]["insideZone"])

    def test_candidate_count_tracks_parametric_max_distance(self):
        near = _zone(zone_id="near", low=99.6, high=99.7)
        within_five = _zone(zone_id="within-five", low=95.0, high=95.2)
        outside_five = _zone(zone_id="outside-five", low=94.0, high=94.2)
        snapshot = self._snapshot([near, within_five, outside_five], [])

        within_three = evaluate_snapshot_role_lifecycle(
            snapshot,
            analysis_time_ms=1_000,
            entry_price=100.0,
            max_distance_pct=3.0,
        )["selector"]
        within_five_selector = evaluate_snapshot_role_lifecycle(
            snapshot,
            analysis_time_ms=1_000,
            entry_price=100.0,
            max_distance_pct=5.0,
        )["selector"]

        self.assertEqual(within_three["candidateCount"], 1)
        self.assertEqual(within_five_selector["candidateCount"], 2)
        self.assertEqual(within_five_selector["maxDistancePct"], 5.0)
        self.assertNotIn(
            "supportCandidateCountWithin3Pct", within_five_selector
        )

    def test_same_fresh_stage_reclaim_conflict_is_visible_by_episode_origin(self):
        fresh = _zone(
            zone_id="fresh", timeframe="15m", low=99.6, high=99.7
        )
        reclaimed = _zone(
            zone_id="reclaimed",
            timeframe="1h",
            state="RECLAIMED_SUPPORT",
            active_role="SUPPORT",
            directional_state="UNRESOLVED",
            low=99.7,
            high=99.8,
        )
        reclaimed["structuralEvents"] = [
            _event("SUPPORT_TOUCH_STARTED", 200),
            _event("SUPPORT_BREAK", 300),
            _event("SUPPORT_RECLAIM", 400),
        ]
        result = evaluate_snapshot_role_lifecycle(
            self._snapshot([fresh], [reclaimed]),
            analysis_time_ms=1_000,
            entry_price=100.0,
        )
        selector = result["selector"]
        self.assertEqual(
            selector["selectedSupport"]["roleLifecycleStage"],
            "FRESH_UNPROVEN",
        )
        self.assertEqual(
            selector["alternateNearestSupport"]["roleLifecycleStage"],
            "FRESH_UNPROVEN",
        )
        self.assertTrue(selector["supportContextConflict"])
        self.assertIn(
            "roleEpisodeOrigin", selector["supportContextConflictFields"]
        )
        self.assertIn(
            "historicalRoleEpisode", selector["supportContextConflictFields"]
        )

    def test_future_zone_availability_is_not_selectable(self):
        future = _zone(zone_id="future", low=99.9, high=100.0)
        future["firstConfirmedAtMs"] = 2_000
        current = _zone(zone_id="current", low=99.7, high=99.8)
        result = evaluate_snapshot_role_lifecycle(
            self._snapshot([future, current], []),
            analysis_time_ms=1_000,
            entry_price=100.0,
        )
        self.assertEqual(result["selector"]["selectedSupportId"], "current")
        self.assertEqual(
            result["selector"]["futureAvailabilityExcludedZoneIds"],
            ["future"],
        )

    def test_unknown_availability_is_fail_closed_and_audited(self):
        unknown = _zone(zone_id="unknown", low=99.9, high=100.0)
        unknown.pop("firstConfirmedAtMs")
        current = _zone(zone_id="current", low=99.7, high=99.8)
        result = evaluate_snapshot_role_lifecycle(
            self._snapshot([unknown, current], []),
            analysis_time_ms=1_000,
            entry_price=100.0,
        )
        unknown_level = next(
            item for item in result["levels"] if item["zoneId"] == "unknown"
        )
        self.assertFalse(unknown_level["availabilityTimestampKnown"])
        self.assertFalse(unknown_level["availableAtAnalysis"])
        self.assertEqual(
            unknown_level["availabilityExclusionReason"],
            "UNKNOWN_AVAILABLE_AT_TIMESTAMP",
        )
        selector = result["selector"]
        self.assertEqual(selector["selectedSupportId"], "current")
        self.assertEqual(selector["unknownAvailabilityExcludedCount"], 1)
        self.assertEqual(
            selector["unknownAvailabilityExcludedZoneIds"], ["unknown"]
        )
        self.assertEqual(
            selector["availabilityPredicate"],
            "availableAtAnalysis is true",
        )
        context = build_role_lifecycle_context(
            self._snapshot([unknown, current], []),
            analysis_time_ms=1_000,
            entry_price=100.0,
            suppressed_max_distance_pct=3.0,
            shared_kernel_result=result,
        )
        self.assertEqual(
            context["nearestGeometricSupport"]["zoneId"], "current"
        )
        self.assertEqual(
            context["geometricSupportAvailability"]
            ["unknownAvailabilityExcludedZoneIds"],
            ["unknown"],
        )

    def test_resistance_availability_is_fail_closed_and_audited_symmetrically(self):
        def resistance(zone_id: str, confirmed_at_ms: int):
            return _zone(
                zone_id=zone_id,
                timeframe="1h",
                origin_kind="HIGH",
                state="ACTIVE_RESISTANCE",
                active_role="RESISTANCE",
                directional_state="RESISTANCE",
                low=100.2,
                high=100.3,
                first_confirmed_at_ms=confirmed_at_ms,
            )

        unknown = resistance("unknown-resistance", 100)
        unknown.pop("firstConfirmedAtMs")
        future = resistance("future-resistance", 2_000)
        current = resistance("current-resistance", 100)
        snapshot = self._snapshot([], [unknown, future, current])
        result = evaluate_snapshot_role_lifecycle(
            snapshot, analysis_time_ms=1_000, entry_price=100.0
        )
        context = build_role_lifecycle_context(
            snapshot,
            analysis_time_ms=1_000,
            entry_price=100.0,
            suppressed_max_distance_pct=3.0,
            shared_kernel_result=result,
        )

        self.assertEqual(
            context["nearestGeometricResistance"]["zoneId"],
            "current-resistance",
        )
        availability = context["geometricResistanceAvailability"]
        self.assertEqual(
            set(availability),
            set(context["geometricSupportAvailability"]),
        )
        self.assertEqual(
            availability["unknownAvailabilityExcludedCount"], 1
        )
        self.assertEqual(
            availability["unknownAvailabilityExcludedZoneIds"],
            ["unknown-resistance"],
        )
        self.assertEqual(
            availability["futureAvailabilityExcludedCount"], 1
        )
        self.assertEqual(
            availability["futureAvailabilityExcludedZoneIds"],
            ["future-resistance"],
        )

    def test_reachability_contract_lists_every_stage(self):
        result = evaluate_snapshot_role_lifecycle(
            self._snapshot([], []), analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(
            tuple(result["selector"]["reachabilityByStage"]),
            ROLE_LIFECYCLE_STAGES,
        )
        self.assertTrue(all(
            value == {"reachableBySelector": False, "N": 0}
            for value in result["selector"]["reachabilityByStage"].values()
        ))


class RoleLifecycleManifestTest(unittest.TestCase):
    def test_manifest_hash_is_exact_and_exposed_by_api(self):
        invalidation = ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST[
            "invalidation"
        ]
        self.assertEqual(
            invalidation["hardInvalidationPredicate"],
            "explicitHardInvalidation == true OR "
            "zoneState IN {BROKEN_SUPPORT,BROKEN_RESISTANCE} OR "
            "directionalState == BROKEN OR brokenWithoutReclaim",
        )
        self.assertEqual(
            invalidation["brokenWithoutReclaimEventUniverse"],
            ["*_BREAK", "*_RECLAIM", "ROLE_FLIPPED_TO_*"],
        )
        transition = ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST[
            "roleTransition"
        ]
        self.assertTrue(
            transition["reclaimOpensNewRoleEpisodeWhenRoleLabelIsUnchanged"]
        )
        payload = json.dumps(
            ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        self.assertEqual(
            hashlib.sha256(payload).hexdigest(),
            ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
        )
        result = evaluate_role_lifecycle(
            _zone(), analysis_time_ms=1_000, entry_price=100.0
        )
        self.assertEqual(
            result["semanticManifestHash"],
            ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
        )

    def test_additive_episode_and_selector_manifests_do_not_mutate_stage_freeze(self):
        self.assertFalse(
            ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST[
                "baseLifecycleStageMutation"
            ]
        )
        self.assertEqual(
            ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST[
                "baseLifecycleManifestHash"
            ],
            ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
        )
        self.assertEqual(
            ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST["version"],
            ROLE_EPISODE_ORIGIN_VERSION,
        )
        self.assertEqual(
            GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST[
                "availabilityPredicate"
            ],
            "availableAtAnalysis is true",
        )
        self.assertEqual(
            GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST["version"],
            GEOMETRIC_SUPPORT_SELECTOR_VERSION,
        )
        for manifest, expected_hash in (
            (
                ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST,
                ROLE_EPISODE_ORIGIN_SEMANTIC_MANIFEST_HASH,
            ),
            (
                GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST,
                GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH,
            ),
        ):
            payload = json.dumps(
                manifest,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
            self.assertEqual(hashlib.sha256(payload).hexdigest(), expected_hash)


class ResearchAdapterParityTest(unittest.TestCase):
    def test_research_adapter_reuses_exact_shared_kernel_results(self):
        confirmed = _new_support_zone(zone_id="confirmed", timeframe="15m")
        confirmed["structuralEvents"].append(
            _event("SUPPORT_TOUCH_STARTED", 500)
        )
        confirmed["directionalState"] = "ACTIVE_SUPPORT"
        confirmed["reactionHistory"] = [_reaction("SUPPORT", 500, 600)]
        failed = _zone(
            zone_id="failed", timeframe="1h", state="BROKEN_SUPPORT",
            active_role=None, directional_state="BROKEN", low=99.7, high=99.8,
        )
        failed["structuralEvents"] = [_event("SUPPORT_BREAK", 300)]
        native = {"timeframes": {
            "15m": {"supportResistance": {"zones": [confirmed]}},
            "1h": {"supportResistance": {"zones": [failed]}},
        }}
        shared = evaluate_snapshot_role_lifecycle(
            native, analysis_time_ms=1_000, entry_price=100.0
        )
        adapter = build_role_lifecycle_context(
            native,
            analysis_time_ms=1_000,
            entry_price=100.0,
            suppressed_max_distance_pct=3.0,
            shared_kernel_result=shared,
        )
        self.assertEqual(adapter["sharedRoleLifecycleKernel"], shared)
        shared_by_key = {
            (item["timeframe"], item["zoneId"]): item
            for item in shared["levels"]
        }
        for level in adapter["levels"]:
            kernel = shared_by_key[(level["timeframe"], level["zoneId"])]
            self.assertEqual(level["roleLifecycleKernel"], kernel)
            for field in (
                "roleLifecycleStage", "contestationState",
                "roleResolutionState",
            ):
                self.assertEqual(level[field], kernel[field], field)
        # Release B exposes the shared causal result additively.  Frozen V0
        # counters are not overwritten when the event-derived kernel differs.
        confirmed_adapter = next(
            item for item in adapter["levels"]
            if item["zoneId"] == "confirmed"
        )
        self.assertEqual(confirmed_adapter["touchCount"], 0)
        self.assertEqual(
            confirmed_adapter["roleLifecycleKernel"]["touchCount"], 3
        )
        failed_adapter = next(
            item for item in adapter["levels"] if item["zoneId"] == "failed"
        )
        self.assertEqual(failed_adapter["breakCount"], 0)
        self.assertEqual(
            failed_adapter["roleLifecycleKernel"]["breakCount"], 1
        )
        # The frozen V0 nearest field may remain legacy-compatible, but the
        # shared selector used by policy must retain FAILED reachability.
        self.assertEqual(shared["selector"]["selectedSupportId"], "failed")
        self.assertTrue(
            shared["selector"]["reachabilityByStage"]
            ["FAILED_CURRENT_ROLE"]["reachableBySelector"]
        )


if __name__ == "__main__":
    unittest.main()
