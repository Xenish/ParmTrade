import unittest

from long_entry_policy.canonical import build_candidate_observation

from role_policy.episodes import (
    attach_delayed_outcome,
    close_policy_episode,
    open_policy_episode,
    reduce_policy_observation,
)
from role_policy.outcomes import FOUR_HOURS_MS, evaluate_original_and_delayed
from role_policy.manifest import (
    ROLE_POLICY_OBSERVE_MANIFEST,
    ROLE_POLICY_OBSERVE_MANIFEST_HASH,
)
from role_policy.evidence_manifest import (
    ROLE_POLICY_EVIDENCE_MANIFEST_HASH,
    ROLE_POLICY_EVIDENCE_MANIFEST_VERSION,
)
from role_policy.policy import (
    PolicyConfigurationError,
    evaluate_role_policy,
    stable_canary_bucket,
)
from role_policy.validation import (
    EvidenceRequirements,
    cluster_bootstrap,
    evaluate_evidence_gate,
    four_day_block_stability,
    holm_adjust,
    paired_force_watch_endpoint,
    reject_endpoint,
    reject_cluster_validation,
)
from role_policy.runtime import (
    ROLE_POLICY_OBSERVATION_SCHEMA_VERSION,
    ROLE_POLICY_EPISODE_SCHEMA_VERSION,
    ROLE_POLICY_OUTCOME_SCHEMA_VERSION,
    ROLE_POLICY_VALIDATION_SCHEMA_VERSION,
    build_policy_validation_report,
    evaluate_live_policy_episodes,
    evaluate_policy_episodes,
    rebuild_policy_episodes,
    update_live_policy_episodes,
)


MINUTE = 60_000


def observation(time_ms, *, desired, raw, stage, support="S1", price=100.0, **extra):
    return {
        "timeMs": time_ms,
        "price": price,
        "selectedSupportId": support,
        "roleLifecycleStage": stage,
        "contestationState": "NORMAL",
        "desiredDecision": desired,
        "rawSignalStatus": raw,
        **extra,
    }


def candles(start_ms, count=18, *, high=101.0, low=99.0):
    result = []
    for index in range(count):
        open_ms = start_ms + index * 15 * MINUTE
        result.append(
            {
                "openTimeMs": open_ms,
                "closeTimeMs": open_ms + 15 * MINUTE,
                "high": high,
                "low": low,
                "close": 100.0,
            }
        )
    return result


class ObservePolicyTest(unittest.TestCase):
    def test_observe_manifest_forbids_enforcement(self):
        self.assertFalse(ROLE_POLICY_OBSERVE_MANIFEST["enforcementAllowed"])
        self.assertEqual(
            ROLE_POLICY_OBSERVE_MANIFEST["decisionContract"]["effectiveDecision"],
            "PASS_THROUGH",
        )
        self.assertEqual(len(ROLE_POLICY_OBSERVE_MANIFEST_HASH), 64)
        self.assertEqual(
            ROLE_POLICY_OBSERVE_MANIFEST["validation"]
            ["actionSpecificEndpoints"]["FORCE_WATCH"]["primary"],
            "DELAYED_MINUS_FIRST_FORCE_WATCH_BLOCK_TP3_FIRST_RATE",
        )
        self.assertFalse(
            ROLE_POLICY_OBSERVE_MANIFEST["episodeContract"]
            ["forceWatchBaselineFallbackAllowed"]
        )
        self.assertEqual(
            ROLE_POLICY_OBSERVE_MANIFEST["validation"]["schemaVersion"],
            ROLE_POLICY_VALIDATION_SCHEMA_VERSION,
        )
        self.assertEqual(
            ROLE_POLICY_OBSERVATION_SCHEMA_VERSION,
            "role-policy-observation-v1.1.0",
        )
        self.assertEqual(
            ROLE_POLICY_EPISODE_SCHEMA_VERSION, "role-policy-episode-v1.4.0"
        )
        self.assertEqual(
            ROLE_POLICY_OUTCOME_SCHEMA_VERSION,
            "role-policy-counterfactual-outcome-v1.3.0",
        )

    def test_force_watch_estimand_manifest_hashes_are_frozen(self):
        self.assertEqual(
            ROLE_POLICY_OBSERVE_MANIFEST_HASH,
            "bfefe9cdee280fd04ae3521df13163fd50a45ceab9e0a1a31a072af2e4ca0c3e",
        )
        self.assertEqual(
            ROLE_POLICY_EVIDENCE_MANIFEST_VERSION,
            "role-policy-evidence-prereg-v1.5.0",
        )
        self.assertEqual(
            ROLE_POLICY_EVIDENCE_MANIFEST_HASH,
            "a92c288aaad1baa34bd1e27f416e848e6b05847d7ba12521da5e6e7146b12cf8",
        )

    def test_action_metric_semantics_are_machine_frozen(self):
        endpoints = ROLE_POLICY_OBSERVE_MANIFEST["validation"][
            "actionSpecificEndpoints"
        ]
        force_watch = endpoints["FORCE_WATCH"]
        self.assertEqual(
            force_watch["reportedAxes"]["tpSl"]["denominator"],
            "PER_ARM_DECISIVE_N",
        )
        self.assertEqual(
            force_watch["reportedAxes"]["mfe"]["denominator"],
            "PER_ARM_COMPLETE_OUTCOME_N",
        )
        self.assertEqual(
            force_watch["pairedGoodSacrifice"],
            {
                "goodDefinition": "TP3_FIRST_OR_MFE_GE_3",
                "numerator": "BASELINE_GOOD_AND_DELAYED_NOT_GOOD",
                "denominator": "EVALUABLE_BASELINE_GOOD_N",
                "naturalNeverEntry": "COUNT_AS_SACRIFICE",
                "censoredDelayedOutcome": "EXCLUDE",
            },
        )
        self.assertEqual(
            force_watch["pairedBadCapture"]["denominator"],
            "EVALUABLE_BASELINE_BAD_N",
        )
        self.assertEqual(
            force_watch["pairedBadCapture"]["naturalNeverEntry"],
            "COUNT_AS_CAPTURE",
        )
        reject = endpoints["REJECT"]
        self.assertEqual(
            reject["axisSpecificSacrificeCapture"]["TP3_FIRST"]["denominator"],
            "FROZEN_COMPARATOR_TP3_FIRST_N",
        )
        self.assertEqual(
            reject["axisSpecificSacrificeCapture"]["MAE_LE_NEG_10"]["denominator"],
            "FROZEN_COMPARATOR_MAE_LE_NEG_10_N",
        )
        self.assertFalse(
            ROLE_POLICY_OBSERVE_MANIFEST["decisionContract"]
            ["genericActionGateFallbackAllowed"]
        )

    def test_every_action_remains_pass_through_even_with_passed_gate(self):
        failed = evaluate_role_policy(
            role_lifecycle_stage="FAILED_CURRENT_ROLE",
            evidence_gates={
                "FAILED_CURRENT_ROLE_REJECT": {
                    "status": "PASSED", "version": "gate-v1",
                }
            },
        )
        self.assertEqual(failed["desiredDecision"], "REJECT")
        self.assertEqual(failed["evidenceGateStatus"], "PASSED")
        self.assertEqual(failed["effectiveDecision"], "PASS_THROUGH")
        watch = evaluate_role_policy(role_lifecycle_stage="FRESH_UNPROVEN")
        self.assertEqual(watch["desiredDecision"], "FORCE_WATCH")
        self.assertEqual(watch["evidenceGateStatus"], "NOT_PASSED")
        self.assertEqual(watch["effectiveDecision"], "PASS_THROUGH")

    def test_generic_action_gate_cannot_promote_any_class(self):
        fresh = evaluate_role_policy(
            role_lifecycle_stage="FRESH_UNPROVEN",
            evidence_gates={
                "FORCE_WATCH": {"status": "PASSED", "version": "generic"}
            },
        )
        failed = evaluate_role_policy(
            role_lifecycle_stage="FAILED_CURRENT_ROLE",
            evidence_gates={
                "REJECT": {"status": "PASSED", "version": "generic"}
            },
        )
        self.assertEqual(fresh["evidenceGateStatus"], "NOT_PASSED")
        self.assertEqual(failed["evidenceGateStatus"], "NOT_PASSED")
        self.assertEqual(fresh["effectiveDecision"], "PASS_THROUGH")
        self.assertEqual(failed["effectiveDecision"], "PASS_THROUGH")

    def test_each_exact_force_watch_hypothesis_is_independent(self):
        gates = {
            "FRESH_UNPROVEN_FORCE_WATCH": {
                "status": "PASSED", "version": "fresh-v1",
            }
        }
        fresh = evaluate_role_policy(
            role_lifecycle_stage="FRESH_UNPROVEN", evidence_gates=gates
        )
        unconfirmed = evaluate_role_policy(
            role_lifecycle_stage="NEW_ROLE_UNCONFIRMED", evidence_gates=gates
        )
        self.assertEqual(fresh["evidenceGateStatus"], "PASSED")
        self.assertEqual(fresh["effectiveDecision"], "PASS_THROUGH")
        self.assertEqual(unconfirmed["evidenceGateStatus"], "NOT_PASSED")

    def test_heavy_contestation_is_never_reject(self):
        result = evaluate_role_policy(
            role_lifecycle_stage="FAILED_CURRENT_ROLE",
            contestation_state="HEAVILY_CONTESTED",
        )
        self.assertEqual(result["desiredDecision"], "OBSERVE_ONLY")

    def test_enforce_mode_is_not_available(self):
        with self.assertRaises(PolicyConfigurationError):
            evaluate_role_policy(role_lifecycle_stage="FAILED", mode="ENFORCE")

    def test_canary_hash_is_frozen_and_not_policy_version_dependent(self):
        self.assertEqual(stable_canary_bucket("role-policy-canary-v1", "BTCUSDT"), 31)
        self.assertEqual(
            stable_canary_bucket("role-policy-canary-v1", "BTCUSDT"),
            stable_canary_bucket("role-policy-canary-v1", "BTCUSDT"),
        )


class PolicyEpisodeTest(unittest.TestCase):
    def _open(self):
        return open_policy_episode(
            policy_episode_id="P1",
            candidate_observation_id="C1",
            market_episode_id="M1",
            symbol="BTCUSDT",
            observation=observation(
                0,
                desired="FORCE_WATCH",
                raw="CONFIRMED",
                stage="NEW_ROLE_UNCONFIRMED",
            ),
        )

    def test_every_path_event_persists_observe_gate_audit_contract(self):
        episode = open_policy_episode(
            policy_episode_id="P-AUDIT",
            candidate_observation_id="C-AUDIT",
            market_episode_id="M-AUDIT",
            symbol="BTCUSDT",
            observation=observation(
                0,
                desired="FORCE_WATCH",
                raw="CONFIRMED",
                stage="FRESH_UNPROVEN",
                evidenceGateHypothesisId="FRESH_UNPROVEN_FORCE_WATCH",
                evidenceGateStatus="PASSED",
                evidenceGateVersion="gate-v1",
                effectiveDecision="PASS_THROUGH",
                policyStatusCap=None,
                policyVersion="role-lifecycle-policy-observe-v1.1",
                policyMode="OBSERVE",
                consumerScope="LONG_ENTRY",
                rolePolicySemanticManifestHash="policy-hash",
                roleLifecycleKernelVersion="kernel-v1",
                roleLifecycleKernelSemanticManifestHash="kernel-hash",
            ),
        )
        event = episode["counterfactualPolicyPathEvents"][0]
        self.assertEqual(event["evidenceGateHypothesisId"],
                         "FRESH_UNPROVEN_FORCE_WATCH")
        self.assertEqual(event["evidenceGateStatus"], "PASSED")
        self.assertEqual(event["evidenceGateVersion"], "gate-v1")
        self.assertEqual(event["effectiveDecision"], "PASS_THROUGH")
        self.assertIsNone(event["policyStatusCap"])
        self.assertEqual(event["policyMode"], "OBSERVE")
        self.assertEqual(event["consumerScope"], "LONG_ENTRY")
        self.assertEqual(event["rolePolicySemanticManifestHash"], "policy-hash")
        self.assertEqual(event["roleLifecycleKernelVersion"], "kernel-v1")

        with self.assertRaisesRegex(ValueError, "PASS_THROUGH"):
            open_policy_episode(
                policy_episode_id="P-UNSAFE",
                candidate_observation_id="C-UNSAFE",
                market_episode_id="M-UNSAFE",
                symbol="BTCUSDT",
                observation=observation(
                    0, desired="FORCE_WATCH", raw="CONFIRMED",
                    stage="FRESH_UNPROVEN",
                    evidenceGateStatus="NOT_PASSED",
                    effectiveDecision="FORCE_WATCH",
                ),
            )

    def test_pre_block_raw_watch_pass_does_not_release_intervention(self):
        episode = open_policy_episode(
            policy_episode_id="P-SEQUENCE",
            candidate_observation_id="C-SEQUENCE",
            market_episode_id="M-SEQUENCE",
            symbol="BTCUSDT",
            observation=observation(
                0, desired="PASS", raw="WATCH",
                stage="NEW_ROLE_CONFIRMED", support="PRE_BLOCK",
            ),
        )
        self.assertEqual(episode["firstUncappedObservationAtMs"], 0)
        self.assertEqual(episode["rawStatusAtFirstUncappedObservation"], "WATCH")
        self.assertIsNone(episode["firstPolicyPassAtMs"])
        self.assertIsNone(episode["firstHypotheticalEntryAtMs"])
        episode = reduce_policy_observation(
            episode,
            observation(
                15 * MINUTE, desired="FORCE_WATCH", raw="CONFIRMED",
                stage="NEW_ROLE_UNCONFIRMED", support="BLOCK_SUPPORT",
            ),
        )
        self.assertEqual(episode["firstForceWatchBlockAtMs"], 15 * MINUTE)
        self.assertEqual(
            episode["supportIdAtFirstForceWatchBlock"], "BLOCK_SUPPORT"
        )
        self.assertIsNone(episode["firstPolicyPassAtMs"])
        self.assertIsNone(episode["firstHypotheticalEntryAtMs"])
        episode = reduce_policy_observation(
            episode,
            observation(
                30 * MINUTE, desired="PASS", raw="WATCH",
                stage="NEW_ROLE_CONFIRMED", support="BLOCK_SUPPORT",
            ),
        )
        self.assertEqual(episode["firstPolicyPassAtMs"], 30 * MINUTE)
        self.assertEqual(episode["rawStatusAtPolicyPass"], "WATCH")
        self.assertFalse(episode["wouldBecomeConfirmedAtPolicyPass"])
        self.assertIsNone(episode["firstHypotheticalEntryAtMs"])
        episode = reduce_policy_observation(
            episode,
            observation(
                45 * MINUTE,
                desired="PASS",
                raw="CONFIRMED",
                stage="NEW_ROLE_CONFIRMED",
                support="BLOCK_SUPPORT",
                price=101.0,
            ),
        )
        self.assertEqual(episode["firstPolicyPassAtMs"], 30 * MINUTE)
        self.assertEqual(episode["firstHypotheticalEntryAtMs"], 45 * MINUTE)
        self.assertEqual(episode["watchDurationMinutes"], 15.0)
        self.assertEqual(episode["timeToHypotheticalEntryMinutes"], 30.0)
        self.assertEqual(episode["postReleaseWaitMinutes"], 15.0)
        self.assertEqual(episode["policyReleaseReason"], "ROLE_CONFIRMED")
        self.assertTrue(episode["sameSupportAtRelease"])
        episode = reduce_policy_observation(
            episode,
            observation(
                60 * MINUTE,
                desired="FORCE_WATCH",
                raw="CONFIRMED",
                stage="NEW_ROLE_UNCONFIRMED",
            ),
        )
        episode = reduce_policy_observation(
            episode,
            observation(
                75 * MINUTE,
                desired="PASS",
                raw="CONFIRMED",
                stage="NEW_ROLE_CONFIRMED",
                price=110.0,
            ),
        )
        self.assertEqual(episode["firstHypotheticalEntryAtMs"], 45 * MINUTE)
        self.assertEqual(episode["firstHypotheticalEntryPrice"], 101.0)

    def test_force_watch_baseline_begins_when_raw_first_becomes_confirmed(self):
        episode = open_policy_episode(
            policy_episode_id="P2",
            candidate_observation_id="C2",
            market_episode_id="M2",
            symbol="BTCUSDT",
            observation=observation(
                0,
                desired="FORCE_WATCH",
                raw="WATCH",
                stage="NEW_ROLE_UNCONFIRMED",
            ),
        )
        self.assertIsNone(episode["firstForceWatchBlockAtMs"])
        episode = reduce_policy_observation(
            episode,
            observation(
                15 * MINUTE,
                desired="FORCE_WATCH",
                raw="CONFIRMED",
                stage="NEW_ROLE_UNCONFIRMED",
                price=102.0,
            ),
        )
        self.assertEqual(episode["firstForceWatchBlockAtMs"], 15 * MINUTE)
        self.assertEqual(episode["firstForceWatchBlockPrice"], 102.0)

    def test_watch_duration_starts_at_first_real_force_watch_block(self):
        episode = open_policy_episode(
            policy_episode_id="P3",
            candidate_observation_id="C3",
            market_episode_id="M3",
            symbol="BTCUSDT",
            observation=observation(
                0, desired="FORCE_WATCH", raw="WATCH",
                stage="NEW_ROLE_UNCONFIRMED",
            ),
        )
        episode = reduce_policy_observation(
            episode,
            observation(
                15 * MINUTE, desired="FORCE_WATCH", raw="CONFIRMED",
                stage="NEW_ROLE_UNCONFIRMED",
            ),
        )
        episode = reduce_policy_observation(
            episode,
            observation(
                45 * MINUTE, desired="PASS", raw="CONFIRMED",
                stage="NEW_ROLE_CONFIRMED",
            ),
        )
        self.assertEqual(episode["watchDurationMinutes"], 30.0)
        self.assertEqual(episode["timeToHypotheticalEntryMinutes"], 30.0)
        self.assertEqual(episode["postReleaseWaitMinutes"], 0.0)

    def test_generic_actionable_pass_without_real_block_has_no_watch_duration(self):
        episode = open_policy_episode(
            policy_episode_id="P4",
            candidate_observation_id="C4",
            market_episode_id="M4",
            symbol="BTCUSDT",
            observation=observation(
                0, desired="FORCE_WATCH", raw="WATCH",
                stage="NEW_ROLE_UNCONFIRMED",
            ),
        )
        episode = reduce_policy_observation(
            episode,
            observation(
                15 * MINUTE, desired="PASS", raw="CONFIRMED",
                stage="NEW_ROLE_CONFIRMED",
            ),
        )
        self.assertIsNone(episode["firstForceWatchBlockAtMs"])
        self.assertEqual(episode["firstPolicyPassAtMs"], 15 * MINUTE)
        self.assertEqual(episode["firstHypotheticalEntryAtMs"], 15 * MINUTE)
        self.assertIsNone(episode["watchDurationMinutes"])
        episode = reduce_policy_observation(
            episode,
            observation(
                30 * MINUTE, desired="FORCE_WATCH", raw="CONFIRMED",
                stage="NEW_ROLE_UNCONFIRMED",
            ),
        )
        self.assertIsNone(episode["firstForceWatchBlockAtMs"])
        self.assertEqual(episode["firstHypotheticalEntryAtMs"], 15 * MINUTE)

    def test_support_change_release_is_distinct(self):
        episode = reduce_policy_observation(
            self._open(),
            observation(
                15 * MINUTE,
                desired="PASS",
                raw="CONFIRMED",
                stage="NEW_ROLE_CONFIRMED",
                support="S2",
            ),
        )
        self.assertEqual(episode["policyReleaseReason"], "SUPPORT_CHANGED")
        self.assertFalse(episode["sameSupportAtRelease"])

    def test_natural_never_release_and_end_data_censoring_are_distinct(self):
        natural = close_policy_episode(
            self._open(), closed_at_ms=MINUTE, reason="EXPIRED"
        )
        self.assertTrue(natural["wouldNeverReleaseWithinLifecycle"])
        self.assertTrue(natural["wouldNeverEnterWithinLifecycle"])
        censored = close_policy_episode(
            self._open(), closed_at_ms=MINUTE, reason="END", end_of_data=True
        )
        self.assertFalse(censored["wouldNeverReleaseWithinLifecycle"])
        self.assertEqual(censored["releaseObservationCensoring"], "END_OF_DATA_CENSORED")
        self.assertEqual(censored["entryObservationCensoring"], "END_OF_DATA_CENSORED")
        evaluated = evaluate_original_and_delayed(
            natural, candles(0, count=17)
        )
        self.assertEqual(evaluated["prePolicyPassPathStatus"], "COMPLETE")
        self.assertEqual(evaluated["prePolicyPassExpectedCandleCount"], 16)
        self.assertEqual(evaluated["prePolicyPassEvaluatedCandleCount"], 16)

    def test_post_block_pass_raw_watch_releases_but_does_not_enter(self):
        episode = reduce_policy_observation(
            self._open(),
            observation(
                15 * MINUTE,
                desired="PASS",
                raw="WATCH",
                stage="NEW_ROLE_CONFIRMED",
            ),
        )
        episode = close_policy_episode(
            episode, closed_at_ms=30 * MINUTE, reason="EXPIRED"
        )
        self.assertEqual(episode["firstPolicyPassAtMs"], 15 * MINUTE)
        self.assertEqual(episode["rawStatusAtPolicyPass"], "WATCH")
        self.assertFalse(episode["wouldNeverReleaseWithinLifecycle"])
        self.assertTrue(episode["wouldNeverEnterWithinLifecycle"])

    def test_lifecycle_close_after_entry_does_not_truncate_four_hour_outcome(self):
        episode = reduce_policy_observation(
            self._open(),
            observation(
                15 * MINUTE,
                desired="PASS",
                raw="CONFIRMED",
                stage="NEW_ROLE_CONFIRMED",
            ),
        )
        episode = close_policy_episode(
            episode, closed_at_ms=30 * MINUTE, reason="SCANNER_EXPIRED"
        )
        series = candles(0, count=20)
        series[2]["high"] = 104.0
        evaluated = evaluate_original_and_delayed(episode, series)
        delayed = evaluated["delayedEntryOutcome"]
        self.assertEqual(evaluated["prePolicyPassPathStatus"], "COMPLETE")
        self.assertEqual(evaluated["prePolicyPassExpectedCandleCount"], 1)
        self.assertEqual(evaluated["prePolicyPassEvaluatedCandleCount"], 1)
        self.assertEqual(delayed["outcomeWindowEndMs"], 15 * MINUTE + FOUR_HOURS_MS)
        self.assertEqual(delayed["outcomeTrackingStatus"], "COMPLETE")
        attached = attach_delayed_outcome(episode, delayed)
        self.assertEqual(attached["delayedOutcome"]["entryTimeMs"], 15 * MINUTE)
        with self.assertRaises(ValueError):
            attach_delayed_outcome(attached, delayed)
        wrong_origin = dict(delayed, entryTimeMs=30 * MINUTE)
        with self.assertRaises(ValueError):
            attach_delayed_outcome(episode, wrong_origin)

    def test_gapped_pre_policy_pass_path_is_censored_not_false(self):
        episode = reduce_policy_observation(
            self._open(),
            observation(
                30 * MINUTE,
                desired="PASS",
                raw="CONFIRMED",
                stage="NEW_ROLE_CONFIRMED",
            ),
        )
        gapped = [
            candle for candle in candles(0, count=18)
            if candle["openTimeMs"] != 15 * MINUTE
        ]
        evaluated = evaluate_original_and_delayed(episode, gapped)
        self.assertEqual(
            evaluated["prePolicyPassPathStatus"],
            "POLICY_OUTCOME_CENSORED",
        )
        self.assertEqual(
            evaluated["prePolicyPassPathReason"],
            "MISSING_OR_GAPPED_CANDLE",
        )
        self.assertEqual(evaluated["prePolicyPassExpectedCandleCount"], 2)
        self.assertEqual(evaluated["prePolicyPassEvaluatedCandleCount"], 1)
        self.assertIsNone(evaluated["tp3TouchedBeforePolicyPass"])


class ValidationTest(unittest.TestCase):
    @staticmethod
    def _axis_outcome(touch, *, origin):
        suffix = "SIGNAL" if origin == "SIGNAL" else "HYPOTHETICAL_ENTRY"
        is_good = touch == "TP3_BEFORE_SL3"
        is_bad = touch == "SL3_BEFORE_TP3"
        return {
            "outcomeTrackingStatus": "COMPLETE",
            "firstTouchOutcome": touch,
            f"MFE_GE_1_FROM_{suffix}": is_good,
            f"MFE_GE_3_FROM_{suffix}": is_good,
            f"MAE_LE_NEG_5_FROM_{suffix}": is_bad,
            f"MAE_LE_NEG_10_FROM_{suffix}": False,
        }

    @staticmethod
    def _row(symbol, original_touch, delayed_touch, day=0):
        original = ValidationTest._axis_outcome(
            original_touch, origin="SIGNAL"
        )
        baseline = ValidationTest._axis_outcome(
            original_touch, origin="HYPOTHETICAL_ENTRY"
        )
        baseline.update({"entryTimeMs": 0, "entryPrice": 100.0})
        delayed = ValidationTest._axis_outcome(
            delayed_touch, origin="HYPOTHETICAL_ENTRY"
        )
        return {
            "symbol": symbol,
            "signalTimeMs": day * 86_400_000,
            "firstHypotheticalEntryAtMs": 1,
            "firstForceWatchBlockAtMs": 0,
            "firstForceWatchBlockPrice": 100.0,
            "watchDurationMinutes": 30,
            "timeToHypotheticalEntryMinutes": 45,
            "postReleaseWaitMinutes": 15,
            "tp3TouchedBeforePolicyPass": False,
            "prePolicyPassPathStatus": "COMPLETE",
            "prePolicyPassPathReason": None,
            "prePolicyPassExpectedCandleCount": 1,
            "prePolicyPassEvaluatedCandleCount": 1,
            "originalEntryOutcome": original,
            "forceWatchBaselineOutcome": baseline,
            "forceWatchBaselineEntryAnchorValid": True,
            "delayedEntryOutcome": delayed,
        }

    def test_force_watch_primary_is_paired_same_episode(self):
        rows = [
            self._row("A", "SL3_BEFORE_TP3", "TP3_BEFORE_SL3"),
            self._row("A", "TP3_BEFORE_SL3", "TP3_BEFORE_SL3", day=1),
            self._row("B", "TP3_BEFORE_SL3", "SL3_BEFORE_TP3"),
        ]
        metrics = paired_force_watch_endpoint(rows)
        self.assertEqual(metrics["pairedDecisiveN"], 3)
        self.assertAlmostEqual(metrics["primaryEffectPctPoints"], 0.0)
        self.assertEqual(metrics["improvedDiscordantN"], 1)
        self.assertEqual(metrics["worsenedDiscordantN"], 1)
        bootstrap = cluster_bootstrap(
            rows,
            lambda sample: paired_force_watch_endpoint(sample)["primaryEffectPctPoints"],
            iterations=100,
        )
        self.assertEqual(bootstrap["clusterN"], 2)

    def test_force_watch_reports_four_axes_and_paired_sacrifice_capture(self):
        first = self._row("A", "TP3_BEFORE_SL3", "SL3_BEFORE_TP3")
        second = self._row("B", "SL3_BEFORE_TP3", "NEITHER")
        third = self._row("C", "NEITHER", "TP3_BEFORE_SL3")
        third["forceWatchBaselineOutcome"].update({
            "MFE_GE_1_FROM_HYPOTHETICAL_ENTRY": True,
            "MFE_GE_3_FROM_HYPOTHETICAL_ENTRY": False,
            "MAE_LE_NEG_5_FROM_HYPOTHETICAL_ENTRY": True,
            "MAE_LE_NEG_10_FROM_HYPOTHETICAL_ENTRY": True,
        })
        metrics = paired_force_watch_endpoint([first, second, third])

        self.assertEqual(metrics["forceWatchBaselineCompleteN"], 3)
        self.assertEqual(metrics["forceWatchBaselineDecisiveN"], 2)
        self.assertEqual(metrics["forceWatchBaselineTp3FirstN"], 1)
        self.assertEqual(metrics["forceWatchBaselineTp3FirstRate"], 0.5)
        self.assertEqual(metrics["forceWatchBaselineSl3FirstRate"], 0.5)
        self.assertAlmostEqual(metrics["forceWatchBaselineMfeGe1Rate"], 2 / 3)
        self.assertAlmostEqual(metrics["forceWatchBaselineMfeGe3Rate"], 1 / 3)
        self.assertAlmostEqual(metrics["forceWatchBaselineMaeLeNeg5Rate"], 2 / 3)
        self.assertAlmostEqual(metrics["forceWatchBaselineMaeLeNeg10Rate"], 1 / 3)

        self.assertEqual(metrics["delayedCompleteN"], 3)
        self.assertEqual(metrics["delayedDecisiveN"], 2)
        self.assertEqual(metrics["delayedTp3FirstRate"], 0.5)
        self.assertEqual(metrics["delayedSl3FirstRate"], 0.5)
        self.assertAlmostEqual(metrics["delayedMfeGe1Rate"], 1 / 3)
        self.assertAlmostEqual(metrics["delayedMfeGe3Rate"], 1 / 3)
        self.assertAlmostEqual(metrics["delayedMaeLeNeg5Rate"], 1 / 3)
        self.assertEqual(metrics["delayedMaeLeNeg10Rate"], 0.0)

        self.assertEqual(metrics["pairedGoodSacrificeN"], 1)
        self.assertEqual(
            metrics["pairedGoodSacrificeEvaluableBaselineGoodN"], 1
        )
        self.assertEqual(metrics["pairedGoodSacrificeRate"], 1.0)
        self.assertEqual(metrics["pairedBadCaptureN"], 2)
        self.assertEqual(
            metrics["pairedBadCaptureEvaluableBaselineBadN"], 2
        )
        self.assertEqual(metrics["pairedBadCaptureRate"], 1.0)
        self.assertEqual(metrics["watchDurationMinutes"], 30)
        self.assertEqual(metrics["timeToHypotheticalEntryMinutes"], 45)
        self.assertEqual(metrics["postReleaseWaitMinutes"], 15)
        self.assertEqual(metrics["policyPathEvaluableN"], 3)
        self.assertEqual(metrics["policyPathCensoredN"], 0)
        self.assertEqual(metrics["policyPathOutcomeCoverage"], 1.0)
        self.assertEqual(metrics["prePolicyPassPathEvaluableN"], 3)
        self.assertEqual(metrics["prePolicyPassPathOutcomeCoverage"], 1.0)
        self.assertEqual(metrics["winnerMissedBeforeReleaseEvaluableN"], 3)

    def test_force_watch_never_falls_back_to_canonical_original_outcome(self):
        row = self._row("A", "SL3_BEFORE_TP3", "TP3_BEFORE_SL3")
        row["forceWatchBaselineOutcome"] = None
        metrics = paired_force_watch_endpoint([row])
        self.assertEqual(metrics["pairedDecisiveN"], 0)
        self.assertEqual(metrics["forceWatchBaselineOutcomeCoverage"], 0.0)
        self.assertEqual(metrics["forceWatchBaselineEvidenceIneligibleN"], 1)
        self.assertEqual(
            metrics["forceWatchBaselineEvidenceIneligibilityCounts"],
            {"MISSING_FORCE_WATCH_BASELINE_OUTCOME": 1},
        )

    def test_invalid_or_censored_force_watch_baseline_is_evidence_ineligible(self):
        invalid = self._row("A", "SL3_BEFORE_TP3", "TP3_BEFORE_SL3")
        invalid["forceWatchBaselineOutcome"]["entryTimeMs"] = MINUTE
        invalid_metrics = paired_force_watch_endpoint([invalid])
        self.assertEqual(invalid_metrics["pairedDecisiveN"], 0)
        self.assertEqual(
            invalid_metrics["forceWatchBaselineEvidenceIneligibilityCounts"],
            {"INVALID_FORCE_WATCH_BASELINE_ANCHOR": 1},
        )

        censored = self._row("A", "SL3_BEFORE_TP3", "TP3_BEFORE_SL3")
        censored["forceWatchBaselineOutcome"]["outcomeTrackingStatus"] = (
            "POLICY_OUTCOME_CENSORED"
        )
        censored_metrics = paired_force_watch_endpoint([censored])
        self.assertEqual(censored_metrics["pairedDecisiveN"], 0)
        self.assertEqual(
            censored_metrics["forceWatchBaselineEvidenceIneligibilityCounts"],
            {"CENSORED_FORCE_WATCH_BASELINE_OUTCOME": 1},
        )

    def test_release_and_hypothetical_entry_rates_are_distinct(self):
        row = self._row("A", "SL3_BEFORE_TP3", "TP3_BEFORE_SL3")
        row.update({
            "firstPolicyPassAtMs": 1,
            "firstHypotheticalEntryAtMs": None,
            "delayedEntryOutcome": None,
            "wouldNeverReleaseWithinLifecycle": False,
        })
        metrics = paired_force_watch_endpoint([row])
        self.assertEqual(metrics["releaseRate"], 1.0)
        self.assertEqual(metrics["hypotheticalEntryRate"], 0.0)
        self.assertIsNone(
            metrics["delayedOutcomeCoverageAmongHypotheticalEntries"]
        )

    def test_censored_delayed_path_is_not_counted_as_mfe3_sacrifice(self):
        row = self._row("A", "TP3_BEFORE_SL3", "SL3_BEFORE_TP3")
        row["forceWatchBaselineOutcome"][
            "MAE_LE_NEG_5_FROM_HYPOTHETICAL_ENTRY"
        ] = True
        row["delayedEntryOutcome"] = {
            "outcomeTrackingStatus": "POLICY_OUTCOME_CENSORED",
            "MFE_GE_3_FROM_HYPOTHETICAL_ENTRY": False,
        }
        metrics = paired_force_watch_endpoint([row])
        self.assertEqual(metrics["mfe3SacrificeEvaluableWinnerN"], 0)
        self.assertIsNone(metrics["mfe3SacrificeRate"])
        self.assertEqual(
            metrics["pairedGoodSacrificeEvaluableBaselineGoodN"], 0
        )
        self.assertIsNone(metrics["pairedGoodSacrificeRate"])
        self.assertEqual(metrics["pairedBadCaptureEvaluableBaselineBadN"], 0)
        self.assertIsNone(metrics["pairedBadCaptureRate"])

    def test_natural_never_release_counts_force_watch_baseline_mfe3_as_missed(self):
        row = self._row("A", "TP3_BEFORE_SL3", "TP3_BEFORE_SL3")
        row["forceWatchBaselineOutcome"][
            "MAE_LE_NEG_5_FROM_HYPOTHETICAL_ENTRY"
        ] = True
        row.update({
            "firstPolicyPassAtMs": None,
            "firstHypotheticalEntryAtMs": None,
            "delayedEntryOutcome": None,
            "wouldNeverReleaseWithinLifecycle": True,
        })
        metrics = paired_force_watch_endpoint([row])
        self.assertEqual(metrics["winnerMissedBeforeReleaseRate"], 1.0)
        self.assertEqual(metrics["mfe3SacrificeRate"], 1.0)
        self.assertEqual(metrics["pairedGoodSacrificeN"], 1)
        self.assertEqual(
            metrics["pairedGoodSacrificeEvaluableBaselineGoodN"], 1
        )
        self.assertEqual(metrics["pairedGoodSacrificeRate"], 1.0)
        self.assertEqual(metrics["pairedBadCaptureEvaluableBaselineBadN"], 1)
        self.assertEqual(metrics["pairedBadCaptureN"], 1)
        self.assertEqual(metrics["pairedBadCaptureRate"], 1.0)

    def test_pre_policy_pass_gap_is_excluded_from_missed_winner_rate(self):
        row = self._row("A", "TP3_BEFORE_SL3", "TP3_BEFORE_SL3")
        row.update({
            "prePolicyPassPathStatus": "POLICY_OUTCOME_CENSORED",
            "prePolicyPassPathReason": "MISSING_OR_GAPPED_CANDLE",
            "tp3TouchedBeforePolicyPass": None,
        })
        metrics = paired_force_watch_endpoint([row])
        self.assertEqual(metrics["prePolicyPassPathCensoredN"], 1)
        self.assertEqual(metrics["prePolicyPassPathOutcomeCoverage"], 0.0)
        self.assertEqual(metrics["winnerMissedBeforeReleaseEvaluableN"], 0)
        self.assertIsNone(metrics["winnerMissedBeforeReleaseRate"])

    def test_eod_censored_policy_paths_reduce_frozen_coverage_denominator(self):
        complete = self._row(
            "COMPLETE", "SL3_BEFORE_TP3", "TP3_BEFORE_SL3"
        )
        censored = []
        for index in range(19):
            row = self._row(
                f"EOD-{index}", "SL3_BEFORE_TP3", "TP3_BEFORE_SL3"
            )
            row.update({
                "firstHypotheticalEntryAtMs": None,
                "delayedEntryOutcome": None,
                "releaseObservationCensoring": "END_OF_DATA_CENSORED",
                "entryObservationCensoring": "END_OF_DATA_CENSORED",
                "prePolicyPassPathStatus": "POLICY_OUTCOME_CENSORED",
                "prePolicyPassPathReason": "NO_POLICY_PASS",
            })
            censored.append(row)
        metrics = paired_force_watch_endpoint([complete, *censored])
        self.assertEqual(metrics["policyPathEvaluableN"], 1)
        self.assertEqual(metrics["policyPathCensoredN"], 19)
        self.assertEqual(metrics["policyPathOutcomeCoverage"], 0.05)
        self.assertEqual(metrics["prePolicyPassPathOutcomeCoverage"], 0.05)
        self.assertEqual(
            metrics["delayedOutcomeCoverageAmongHypotheticalEntries"], 1.0
        )
        gate = evaluate_evidence_gate(
            metrics=metrics,
            requirements=EvidenceRequirements(1, 1, 1),
            validation_context="OFFLINE_VALIDATION",
            adjusted_p_value=0.01,
            one_sided_lower_bound=1.0,
            unique_symbol_n=20,
            unique_symbol_day_n=20,
            block_stability={"stable": True},
            frozen_guardrails={"releaseRate": {"min": 0.0}},
            gate_version="gate-v1",
        )
        self.assertEqual(gate["evidenceGateStatus"], "NOT_PASSED")
        self.assertIn("INSUFFICIENT_OUTCOME_COVERAGE", gate["reasons"])

    def test_reject_reports_four_axes_with_complete_outcome_denominators(self):
        class_tp = self._row("A", "TP3_BEFORE_SL3", "NEITHER")
        class_sl = self._row("B", "SL3_BEFORE_TP3", "NEITHER")
        class_tail = self._row("C", "NEITHER", "NEITHER")
        class_tail["originalEntryOutcome"].update({
            "MFE_GE_1_FROM_SIGNAL": True,
            "MFE_GE_3_FROM_SIGNAL": False,
            "MAE_LE_NEG_5_FROM_SIGNAL": True,
            "MAE_LE_NEG_10_FROM_SIGNAL": True,
        })
        class_censored = self._row("D", "TP3_BEFORE_SL3", "NEITHER")
        class_censored["originalEntryOutcome"]["outcomeTrackingStatus"] = (
            "POLICY_OUTCOME_CENSORED"
        )
        comparator_tp = self._row("E", "TP3_BEFORE_SL3", "NEITHER")
        comparator_mfe1 = self._row("F", "NEITHER", "NEITHER")
        comparator_mfe1["originalEntryOutcome"]["MFE_GE_1_FROM_SIGNAL"] = True

        metrics = reject_endpoint(
            [class_tp, class_sl, class_tail, class_censored],
            [comparator_tp, comparator_mfe1],
        )
        self.assertEqual(metrics["classN"], 4)
        self.assertEqual(metrics["classCompleteN"], 3)
        self.assertEqual(metrics["classOutcomeCoverage"], 0.75)
        self.assertEqual(metrics["classDecisiveN"], 2)
        self.assertEqual(metrics["classTp3FirstRate"], 0.5)
        self.assertEqual(metrics["classSl3FirstRate"], 0.5)
        self.assertAlmostEqual(metrics["classMfeGe1Rate"], 2 / 3)
        self.assertAlmostEqual(metrics["classMfeGe3Rate"], 1 / 3)
        self.assertAlmostEqual(metrics["classMaeLeNeg5Rate"], 2 / 3)
        self.assertAlmostEqual(metrics["classMaeLeNeg10Rate"], 1 / 3)
        self.assertEqual(metrics["classGoodCompositionN"], 1)
        self.assertEqual(metrics["classGoodCompositionDenominatorCompleteN"], 3)
        self.assertAlmostEqual(metrics["classGoodCompositionRate"], 1 / 3)
        self.assertEqual(metrics["classBadCompositionN"], 2)
        self.assertEqual(metrics["classBadCompositionDenominatorCompleteN"], 3)
        self.assertAlmostEqual(metrics["classBadCompositionRate"], 2 / 3)

        self.assertEqual(
            metrics["sacrificeCaptureUniverseStatus"],
            "NOT_APPLICABLE_DISJOINT_OR_CONTEXTUAL_COMPARATOR",
        )
        self.assertNotIn("tp3GoodSacrificeRate", metrics)

        self.assertEqual(metrics["comparatorCompleteN"], 2)
        self.assertEqual(metrics["comparatorDecisiveN"], 1)
        self.assertEqual(metrics["comparatorTp3FirstRate"], 1.0)
        self.assertEqual(metrics["comparatorSl3FirstRate"], 0.0)
        self.assertEqual(metrics["comparatorMfeGe1Rate"], 1.0)
        self.assertEqual(metrics["comparatorMfeGe3Rate"], 0.5)
        self.assertEqual(metrics["comparatorMaeLeNeg5Rate"], 0.0)
        self.assertEqual(metrics["comparatorMaeLeNeg10Rate"], 0.0)

        all_applicable = [
            class_tp, class_sl, class_tail, class_censored,
            comparator_tp, comparator_mfe1,
        ]
        universe = reject_endpoint(
            [class_tp, class_sl, class_tail, class_censored],
            all_applicable,
            sacrifice_capture_universe=True,
        )
        self.assertEqual(
            universe["sacrificeCaptureUniverseStatus"],
            "FROZEN_SUPERSET_UNIVERSE",
        )
        for name in (
            "tp3GoodSacrificeRate", "mfeGe1GoodSacrificeRate",
            "mfeGe3GoodSacrificeRate", "sl3BadCaptureRate",
            "maeLeNeg5BadCaptureRate", "maeLeNeg10BadCaptureRate",
        ):
            if universe[name] is not None:
                self.assertLessEqual(universe[name], 1.0)
        with self.assertRaisesRegex(ValueError, "superset universe"):
            reject_endpoint(
                [class_tp], [comparator_tp],
                sacrifice_capture_universe=True,
            )

    def test_reject_bootstrap_resamples_symbol_clusters(self):
        class_rows = [self._row("A", "SL3_BEFORE_TP3", "SL3_BEFORE_TP3")]
        comparator_rows = [
            self._row("A", "TP3_BEFORE_SL3", "TP3_BEFORE_SL3"),
            self._row("B", "TP3_BEFORE_SL3", "TP3_BEFORE_SL3"),
        ]
        result = reject_cluster_validation(
            class_rows, comparator_rows, iterations=50
        )
        self.assertEqual(result["symbolCluster"]["clusterN"], 2)

    def test_holm_is_monotone_and_family_adjusted(self):
        adjusted = holm_adjust({"A": 0.01, "B": 0.03, "C": 0.04})
        self.assertAlmostEqual(adjusted["A"], 0.03)
        self.assertAlmostEqual(adjusted["B"], 0.06)
        self.assertAlmostEqual(adjusted["C"], 0.06)

    def test_two_supported_opposite_blocks_fail(self):
        result = four_day_block_stability(
            [
                {"decisiveN": 20, "effect": -1},
                {"decisiveN": 20, "effect": -2},
                {"decisiveN": 2, "effect": -100},
            ],
            minimum_decisive_n=10,
        )
        self.assertFalse(result["stable"])
        self.assertEqual(result["oppositeDirectionBlockN"], 2)

    def test_missing_evidence_never_auto_passes(self):
        gate = evaluate_evidence_gate(
            metrics=None,
            requirements=None,
            validation_context="OFFLINE_VALIDATION",
            adjusted_p_value=None,
            one_sided_lower_bound=None,
            unique_symbol_n=None,
            unique_symbol_day_n=None,
            block_stability=None,
            frozen_guardrails=None,
            gate_version=None,
        )
        self.assertEqual(gate["evidenceGateStatus"], "NOT_PASSED")
        self.assertEqual(gate["requiredOutcomeCoverage"], 0.95)

    def test_fully_specified_gate_can_pass_but_does_not_enforce(self):
        gate = evaluate_evidence_gate(
            metrics={
                "pairedDecisiveN": 250,
                "forceWatchBaselineOutcomeCoverage": 0.98,
                "policyPathOutcomeCoverage": 0.98,
                "prePolicyPassPathOutcomeCoverage": 0.98,
                "delayedOutcomeCoverageAmongReleased": 0.97,
                "releaseRate": 0.8,
            },
            requirements=EvidenceRequirements(200, 40, 80),
            validation_context="OFFLINE_VALIDATION",
            adjusted_p_value=0.01,
            one_sided_lower_bound=1.0,
            unique_symbol_n=50,
            unique_symbol_day_n=100,
            block_stability={"stable": True},
            frozen_guardrails={"releaseRate": {"min": 0.7}},
            gate_version="gate-v1",
        )
        self.assertEqual(gate["evidenceGateStatus"], "PASSED")
        policy = evaluate_role_policy(
            role_lifecycle_stage="FRESH_UNPROVEN",
            evidence_gates={
                "FRESH_UNPROVEN_FORCE_WATCH": {
                    "status": "PASSED", "version": "gate-v1",
                }
            },
        )
        self.assertEqual(policy["effectiveDecision"], "PASS_THROUGH")

    def test_offline_force_watch_gate_requires_delayed_coverage_too(self):
        gate = evaluate_evidence_gate(
            metrics={
                "pairedDecisiveN": 250,
                "forceWatchBaselineOutcomeCoverage": 1.0,
                "policyPathOutcomeCoverage": 1.0,
                "prePolicyPassPathOutcomeCoverage": 1.0,
                "delayedOutcomeCoverageAmongReleased": 0.80,
                "releaseRate": 0.8,
            },
            requirements=EvidenceRequirements(200, 40, 80),
            validation_context="OFFLINE_VALIDATION",
            adjusted_p_value=0.01,
            one_sided_lower_bound=1.0,
            unique_symbol_n=50,
            unique_symbol_day_n=100,
            block_stability={"stable": True},
            frozen_guardrails={"releaseRate": {"min": 0.7}},
            gate_version="gate-v1",
        )
        self.assertEqual(gate["evidenceGateStatus"], "NOT_PASSED")
        self.assertIn("INSUFFICIENT_OUTCOME_COVERAGE", gate["reasons"])

    def test_reject_gate_requires_frozen_comparator_arm_power_and_support(self):
        metrics = {
            "decisiveN": 250,
            "comparatorDecisiveN": 250,
            "classOutcomeCoverage": 1.0,
            "comparatorOutcomeCoverage": 1.0,
            "classBadCompositionRate": 0.8,
        }
        common = {
            "metrics": metrics,
            "validation_context": "OFFLINE_VALIDATION",
            "adjusted_p_value": 0.01,
            "one_sided_lower_bound": 1.0,
            "unique_symbol_n": 50,
            "unique_symbol_day_n": 100,
            "block_stability": {"stable": True},
            "frozen_guardrails": {
                "classBadCompositionRate": {"min": 0.7}
            },
            "gate_version": "reject-gate-v1",
        }
        missing = evaluate_evidence_gate(
            requirements=EvidenceRequirements(200, 40, 80),
            comparator_unique_symbol_n=50,
            comparator_unique_symbol_day_n=100,
            **common,
        )
        self.assertEqual(missing["evidenceGateStatus"], "NOT_PASSED")
        self.assertIn(
            "MISSING_FROZEN_COMPARATOR_POWER_REQUIREMENTS",
            missing["reasons"],
        )
        requirements = EvidenceRequirements(
            200, 40, 80,
            required_comparator_decisive_n=200,
            required_comparator_unique_symbol_n=40,
            required_comparator_unique_symbol_day_n=80,
        )
        thin = evaluate_evidence_gate(
            requirements=requirements,
            comparator_unique_symbol_n=10,
            comparator_unique_symbol_day_n=20,
            **common,
        )
        self.assertIn("INSUFFICIENT_COMPARATOR_UNIQUE_SYMBOL_N", thin["reasons"])
        self.assertIn(
            "INSUFFICIENT_COMPARATOR_UNIQUE_SYMBOL_DAY_N", thin["reasons"]
        )
        passed = evaluate_evidence_gate(
            requirements=requirements,
            comparator_unique_symbol_n=50,
            comparator_unique_symbol_day_n=100,
            **common,
        )
        self.assertEqual(passed["evidenceGateStatus"], "PASSED")


class RuntimeIntegrationTest(unittest.TestCase):
    @staticmethod
    def _candidate(
        time_ms, *, stage, desired, support="S1", contestation="NORMAL",
        raw="CONFIRMED", signal_time_ms=15 * MINUTE, signal_price=90.0,
        market_id="M1",
    ):
        return {
            "symbol": "A",
            "signalTimeMs": signal_time_ms,
            "signalPrice": signal_price,
            "marketEpisodeSignalTimeMs": signal_time_ms,
            "marketEpisodeSignalPrice": signal_price,
            "analysisPrice": 100.0 + time_ms / MINUTE,
            "candidateObservationTimeMs": time_ms,
            "signalStatus": raw,
            "candidateObservationId": f"C:{time_ms}",
            "marketEpisodeId": market_id,
            "marketStructureRolePolicy": {
                "selectedSupportId": support,
                "selectedSupport": {
                    "roleLifecycleStage": stage,
                    "contestationState": contestation,
                },
                "roleLifecycleStage": stage,
                "contestationState": contestation,
                "desiredDecision": desired,
                "selectorOutcome": "SELECTED",
            },
        }

    def test_runtime_path_event_persists_exact_selector_provenance(self):
        candidate = self._candidate(
            15 * MINUTE,
            stage="ESTABLISHED_CURRENT_ROLE",
            desired="PASS",
            support="SUP-X",
        )
        policy = candidate["marketStructureRolePolicy"]
        policy["selectedSupport"].update({
            "zoneId": "SUP-X",
            "timeframe": "1h",
            "distancePct": 0.42,
            "signedDistancePct": 0.42,
            "insideZone": False,
        })
        policy.update({
            "policyVersion": "role-policy-source-version",
            "rolePolicySemanticManifestHash": "role-policy-source-hash",
            "roleLifecycleKernelVersion": "kernel-source-version",
            "roleLifecycleKernelSemanticManifestHash": "kernel-source-hash",
            "selectorTelemetry": {
                "candidateCount": 3,
                "selectorVersion": "selector-source-version",
                "selectorSemanticManifestHash": "selector-source-hash",
            },
        })
        timeline = [{
            "effectiveTimeUtc": "1970-01-01T00:15:00+00:00",
            "status": "COMPLETED",
            "candidateObservations": [candidate],
        }]
        episodes = rebuild_policy_episodes(timeline)
        event = episodes[0]["counterfactualPolicyPathEvents"][0]
        self.assertEqual(
            ROLE_POLICY_OBSERVATION_SCHEMA_VERSION,
            event["rolePolicyObservationSchemaVersion"],
        )
        self.assertEqual("SUP-X", event["selectedSupportId"])
        self.assertEqual("1h", event["selectedTimeframe"])
        self.assertEqual(0.42, event["selectedDistancePct"])
        self.assertEqual(0.42, event["selectedSignedDistancePct"])
        self.assertFalse(event["selectedInsideZone"])
        self.assertEqual(3, event["candidateCount"])
        self.assertEqual("SELECTED", event["selectorOutcome"])
        self.assertEqual(
            "selector-source-version", event["geometricSupportSelectorVersion"]
        )
        self.assertEqual(
            "selector-source-hash",
            event["geometricSupportSelectorSemanticManifestHash"],
        )
        self.assertEqual("kernel-source-version", event["roleLifecycleKernelVersion"])
        self.assertEqual(
            "kernel-source-hash", event["roleLifecycleKernelSemanticManifestHash"]
        )
        self.assertEqual("role-policy-source-version", event["rolePolicyVersion"])
        self.assertEqual(
            "role-policy-source-hash", event["rolePolicySemanticManifestHash"]
        )

    def test_runtime_original_anchor_comes_from_canonical_history(self):
        timeline = [
            {
                "effectiveTimeUtc": "1970-01-01T00:15:00+00:00",
                "status": "COMPLETED",
                "candidateObservations": [self._candidate(
                    15 * MINUTE,
                    stage="NEW_ROLE_UNCONFIRMED",
                    desired="FORCE_WATCH",
                )],
            },
            {
                "effectiveTimeUtc": "1970-01-01T00:30:00+00:00",
                "status": "COMPLETED",
                "candidateObservations": [self._candidate(
                    30 * MINUTE,
                    stage="NEW_ROLE_CONFIRMED",
                    desired="PASS",
                )],
            },
        ]
        history = {"signals": [{
            "signalId": "M1",
            "signalTimeMs": 15 * MINUTE,
            "signalPrice": 90.0,
            "closedAt": "1970-01-01T00:45:00+00:00",
            "closedReason": "EXPIRED",
            "lifecycleStatus": "EXPIRED",
        }]}
        episode = rebuild_policy_episodes(
            timeline, canonical_history=history
        )[0]
        self.assertEqual(episode["signalTimeMs"], 15 * MINUTE)
        self.assertEqual(episode["signalPrice"], 90.0)
        self.assertEqual(episode["startedAtMs"], 15 * MINUTE)
        self.assertEqual(episode["canonicalSignalAnchorStatus"], "BOUND_TO_HISTORY")
        self.assertEqual(episode["firstHypotheticalEntryAtMs"], 30 * MINUTE)

    def test_batch_observation_time_mismatch_is_persisted_and_evidence_excluded(self):
        candidate = self._candidate(
            0,
            stage="FAILED_CURRENT_ROLE",
            desired="REJECT",
            signal_time_ms=0,
        )
        timeline = [{
            "effectiveTimeUtc": "1970-01-01T00:15:00+00:00",
            "status": "COMPLETED",
            "candidateObservations": [candidate],
        }]
        history = {"signals": [{
            "signalId": "M1",
            "signalTimeMs": 0,
            "signalPrice": 90.0,
            "lifecycleStatus": "ACTIVE_AT_RANGE_END",
            "closedAt": None,
        }]}
        episode = rebuild_policy_episodes(
            timeline, canonical_history=history
        )[0]
        self.assertEqual(episode["startedAtMs"], 0)
        self.assertEqual(
            episode["policyObservationTimingStatus"],
            "INVALID_BATCH_EFFECTIVE_TIME_MISMATCH",
        )
        self.assertEqual(
            episode["counterfactualPolicyPathEvents"][0]["timeMs"], 0
        )
        self.assertEqual(
            episode["counterfactualPolicyPathEvents"][0]
            ["batchEffectiveTimeMs"],
            15 * MINUTE,
        )
        report = build_policy_validation_report(
            [episode], bootstrap_iterations=0
        )
        self.assertEqual(report["evidenceEligibleEpisodeN"], 0)
        self.assertEqual(report["excludedInvalidPolicyObservationTimingN"], 1)
        self.assertEqual(
            report["evidenceExclusionReasonCounts"]
            ["INVALID_POLICY_OBSERVATION_TIMING"],
            1,
        )

    def test_batch_and_live_require_exact_candidate_observation_time(self):
        candidate = self._candidate(
            0, stage="NEW_ROLE_UNCONFIRMED", desired="FORCE_WATCH",
            signal_time_ms=0,
        )
        history = {"signals": [{
            "signalId": "M1",
            "signalTimeMs": 0,
            "signalPrice": 90.0,
            "lifecycleStatus": "ACTIVE",
            "closedAt": None,
        }]}
        live = update_live_policy_episodes(
            [candidate], canonical_history=history,
            evaluation_time_ms=999 * MINUTE,
        )[0]
        self.assertEqual(live["startedAtMs"], 0)
        self.assertEqual(
            live["counterfactualPolicyPathEvents"][0]["timeMs"], 0
        )
        for invalid in (None, -1, True, 1.5):
            malformed = dict(candidate)
            if invalid is None:
                malformed.pop("candidateObservationTimeMs")
            else:
                malformed["candidateObservationTimeMs"] = invalid
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(
                    ValueError, "candidateObservationTimeMs"
                ):
                    update_live_policy_episodes(
                        [malformed], canonical_history=history,
                        evaluation_time_ms=999 * MINUTE,
                    )
                with self.assertRaisesRegex(
                    ValueError, "candidateObservationTimeMs"
                ):
                    rebuild_policy_episodes([{
                        "effectiveTimeUtc": "1970-01-01T00:00:00+00:00",
                        "status": "COMPLETED",
                        "candidateObservations": [malformed],
                    }], canonical_history=history)
        future = dict(candidate)
        future["candidateObservationTimeMs"] = MINUTE
        future["candidateObservationId"] = "C:FUTURE"
        with self.assertRaisesRegex(ValueError, "after evaluation_time_ms"):
            update_live_policy_episodes(
                [future], canonical_history=history, evaluation_time_ms=0
            )

    def test_policy_path_first_observation_after_signal_has_causal_lag(self):
        timeline = [{
            "effectiveTimeUtc": "1970-01-01T00:15:00+00:00",
            "status": "COMPLETED",
            "candidateObservations": [self._candidate(
                15 * MINUTE,
                stage="NEW_ROLE_UNCONFIRMED",
                desired="FORCE_WATCH",
                signal_time_ms=0,
            )],
        }]
        history = {"signals": [{
            "signalId": "M1",
            "signalTimeMs": 0,
            "signalPrice": 90.0,
            "lifecycleStatus": "ACTIVE_AT_RANGE_END",
            "closedAt": None,
        }]}
        episode = rebuild_policy_episodes(
            timeline, canonical_history=history
        )[0]
        self.assertEqual(episode["canonicalSignalAnchorStatus"], "BOUND_TO_HISTORY")
        self.assertEqual(episode["policyObservationLagMs"], 15 * MINUTE)
        report = build_policy_validation_report([episode], bootstrap_iterations=5)
        self.assertEqual(report["evidenceEligibleEpisodeN"], 1)

    def test_future_canonical_signal_anchor_is_invalid(self):
        candidate = self._candidate(
            15 * MINUTE,
            stage="FAILED_CURRENT_ROLE",
            desired="REJECT",
            signal_time_ms=30 * MINUTE,
        )
        history = {"signals": [{
            "signalId": "M1",
            "signalTimeMs": 30 * MINUTE,
            "signalPrice": 90.0,
            "lifecycleStatus": "ACTIVE",
            "closedAt": None,
        }]}
        episode = update_live_policy_episodes(
            [candidate], canonical_history=history,
            evaluation_time_ms=15 * MINUTE,
        )[0]
        self.assertEqual(
            episode["canonicalSignalAnchorStatus"], "INVALID_HISTORY_ANCHOR"
        )
        self.assertIsNone(episode["policyObservationLagMs"])

    def test_same_signal_candle_analysis_times_create_distinct_live_path_events(self):
        signal_time = 15 * MINUTE
        raw_first = self._candidate(
            signal_time,
            stage="NEW_ROLE_UNCONFIRMED",
            desired="FORCE_WATCH",
            signal_time_ms=signal_time,
        )
        raw_first.pop("candidateObservationTimeMs")
        raw_first.pop("candidateObservationId")
        raw_first["analysisTimeMs"] = signal_time
        first = build_candidate_observation(
            raw_first,
            canonical_lifecycle={
                "signalId": "M1", "signalTimeMs": signal_time,
                "signalPrice": 90.0,
            },
        )
        raw_second = self._candidate(
            signal_time,
            stage="NEW_ROLE_CONFIRMED",
            desired="PASS",
            signal_time_ms=signal_time,
        )
        raw_second.pop("candidateObservationTimeMs")
        raw_second.pop("candidateObservationId")
        raw_second["analysisTimeMs"] = 30 * MINUTE
        second = build_candidate_observation(
            raw_second,
            canonical_lifecycle={
                "signalId": "M1", "signalTimeMs": signal_time,
                "signalPrice": 90.0,
            },
        )
        self.assertNotEqual(
            first["candidateObservationId"], second["candidateObservationId"]
        )
        self.assertEqual(first["candidateObservationTimeSource"], "ANALYSIS_TIME")
        history = {"signals": [{
            "signalId": "M1", "signalTimeMs": signal_time,
            "signalPrice": 90.0, "lifecycleStatus": "ACTIVE",
            "closedAt": None,
        }]}
        episodes = update_live_policy_episodes(
            [first], canonical_history=history,
            evaluation_time_ms=signal_time,
        )
        episode = update_live_policy_episodes(
            [second], canonical_history=history,
            persisted_episodes=episodes,
            evaluation_time_ms=30 * MINUTE,
        )[0]
        self.assertEqual(
            [event["timeMs"] for event in episode["counterfactualPolicyPathEvents"]],
            [signal_time, 30 * MINUTE],
        )
        self.assertEqual(episode["firstForceWatchBlockAtMs"], signal_time)
        self.assertEqual(episode["firstPolicyPassAtMs"], 30 * MINUTE)
        self.assertEqual(episode["firstHypotheticalEntryAtMs"], 30 * MINUTE)

    def test_live_policy_path_uses_current_price_at_observation_time(self):
        first = self._candidate(
            15 * MINUTE, stage="NEW_ROLE_UNCONFIRMED",
            desired="FORCE_WATCH", signal_time_ms=15 * MINUTE,
        )
        first["analysisPrice"] = 90.0
        first["currentPrice"] = 101.0
        first["currentPriceObservedAtMs"] = 15 * MINUTE
        second = self._candidate(
            30 * MINUTE, stage="NEW_ROLE_CONFIRMED", desired="PASS",
            signal_time_ms=15 * MINUTE,
        )
        second["analysisPrice"] = 91.0
        second["currentPrice"] = 104.0
        second["currentPriceObservedAtMs"] = 30 * MINUTE
        history = {"signals": [{
            "signalId": "M1", "signalTimeMs": 15 * MINUTE,
            "signalPrice": 90.0, "lifecycleStatus": "ACTIVE",
            "closedAt": None,
        }]}
        episodes = update_live_policy_episodes(
            [first], canonical_history=history,
            evaluation_time_ms=15 * MINUTE,
        )
        episode = update_live_policy_episodes(
            [second], canonical_history=history,
            persisted_episodes=episodes,
            evaluation_time_ms=30 * MINUTE,
        )[0]
        events = episode["counterfactualPolicyPathEvents"]
        self.assertEqual(events[0]["price"], 101.0)
        self.assertEqual(events[1]["price"], 104.0)
        self.assertEqual(
            events[0]["policyObservationPriceSource"],
            "CURRENT_PRICE_AT_EXACT_OBSERVATION_TIME",
        )
        self.assertEqual(episode["firstForceWatchBlockPrice"], 101.0)
        self.assertEqual(episode["firstPolicyPassPrice"], 104.0)
        self.assertEqual(episode["firstHypotheticalEntryPrice"], 104.0)
        self.assertEqual(episode["policyObservationPriceStatus"], "VALID")

    def test_live_analysis_price_fallback_is_evidence_ineligible(self):
        candidate = self._candidate(
            15 * MINUTE, stage="FAILED_CURRENT_ROLE", desired="REJECT",
            signal_time_ms=15 * MINUTE,
        )
        candidate.pop("currentPrice", None)
        history = {"signals": [{
            "signalId": "M1", "signalTimeMs": 15 * MINUTE,
            "signalPrice": 90.0, "lifecycleStatus": "ACTIVE",
            "closedAt": None,
        }]}
        episode = update_live_policy_episodes(
            [candidate], canonical_history=history,
            evaluation_time_ms=15 * MINUTE,
        )[0]
        self.assertEqual(
            episode["policyObservationPriceStatus"],
            "EVIDENCE_INELIGIBLE_PRICE_TIME_ALIGNMENT",
        )
        report = build_policy_validation_report([episode], bootstrap_iterations=0)
        self.assertEqual(report["evidenceEligibleEpisodeN"], 0)
        self.assertEqual(report["excludedInvalidPolicyObservationPriceN"], 1)

    def test_live_current_price_without_atomic_timestamp_is_evidence_ineligible(self):
        candidate = self._candidate(
            15 * MINUTE, stage="FAILED_CURRENT_ROLE", desired="REJECT",
            signal_time_ms=15 * MINUTE,
        )
        candidate["currentPrice"] = 105.0
        candidate.pop("currentPriceObservedAtMs", None)
        history = {"signals": [{
            "signalId": "M1", "signalTimeMs": 15 * MINUTE,
            "signalPrice": 90.0, "lifecycleStatus": "ACTIVE",
            "closedAt": None,
        }]}
        episode = update_live_policy_episodes(
            [candidate], canonical_history=history,
            evaluation_time_ms=15 * MINUTE,
        )[0]
        event = episode["counterfactualPolicyPathEvents"][0]
        self.assertEqual(event["price"], 105.0)
        self.assertEqual(
            event["policyObservationPriceSource"],
            "CURRENT_PRICE_UNTIMESTAMPED_OR_MISALIGNED",
        )
        self.assertFalse(event["policyObservationPriceEvidenceEligible"])
        self.assertEqual(
            episode["policyObservationPriceStatus"],
            "EVIDENCE_INELIGIBLE_PRICE_TIME_ALIGNMENT",
        )

    def test_batch_analysis_time_equals_effective_time_is_valid(self):
        raw = self._candidate(
            15 * MINUTE, stage="FAILED_CURRENT_ROLE", desired="REJECT",
            signal_time_ms=0,
        )
        raw.pop("candidateObservationTimeMs")
        raw.pop("candidateObservationId")
        raw["analysisTimeMs"] = 15 * MINUTE
        raw["analysisPrice"] = 123.0
        # Actual historical candidates carry both fields.  currentPrice must
        # not steal the frozen batch effective-time price anchor.
        raw["currentPrice"] = 999.0
        candidate = build_candidate_observation(
            raw,
            canonical_lifecycle={
                "signalId": "M1", "signalTimeMs": 0, "signalPrice": 90.0,
            },
        )
        episode = rebuild_policy_episodes([{
            "effectiveTimeUtc": "1970-01-01T00:15:00+00:00",
            "status": "COMPLETED", "candidateObservations": [candidate],
        }], canonical_history={"signals": [{
            "signalId": "M1", "signalTimeMs": 0, "signalPrice": 90.0,
            "lifecycleStatus": "ACTIVE_AT_RANGE_END", "closedAt": None,
        }]})[0]
        self.assertEqual(episode["policyObservationTimingStatus"], "VALID")
        self.assertEqual(episode["policyObservationPriceStatus"], "VALID")
        self.assertEqual(episode["policyObservationLagMs"], 15 * MINUTE)
        event = episode["counterfactualPolicyPathEvents"][0]
        self.assertEqual(event["price"], 123.0)
        self.assertEqual(
            event["policyObservationPriceSource"],
            "ANALYSIS_PRICE_AT_BATCH_EFFECTIVE_TIME",
        )
        self.assertTrue(event["policyObservationPriceEvidenceEligible"])
        report = build_policy_validation_report([episode], bootstrap_iterations=0)
        self.assertEqual(report["evidenceEligibleEpisodeN"], 1)

    def test_no_support_at_admission_cannot_retroactively_force_watch(self):
        first = self._candidate(
            0,
            stage=None,
            desired="OBSERVE_ONLY",
            support=None,
            signal_time_ms=0,
            signal_price=100.0,
        )
        first["marketStructureRolePolicy"]["selectedSupport"] = None
        first["marketStructureRolePolicy"]["selectorOutcome"] = (
            "NO_APPLICABLE_SUPPORT"
        )
        later = self._candidate(
            15 * MINUTE,
            stage="NEW_ROLE_UNCONFIRMED",
            desired="FORCE_WATCH",
            signal_time_ms=0,
            signal_price=100.0,
        )
        timeline = [
            {
                "effectiveTimeUtc": "1970-01-01T00:00:00+00:00",
                "status": "COMPLETED",
                "candidateObservations": [first],
            },
            {
                "effectiveTimeUtc": "1970-01-01T00:15:00+00:00",
                "status": "COMPLETED",
                "candidateObservations": [later],
            },
        ]
        history = {"signals": [{
            "signalId": "M1",
            "signalTimeMs": 0,
            "signalPrice": 100.0,
            "lifecycleStatus": "ACTIVE_AT_RANGE_END",
            "closedAt": None,
        }]}
        episode = rebuild_policy_episodes(
            timeline, canonical_history=history
        )[0]
        self.assertEqual(episode["startedAtMs"], 0)
        self.assertEqual(episode["firstPolicyPassAtMs"], 0)
        self.assertEqual(episode["firstHypotheticalEntryAtMs"], 0)
        self.assertEqual(episode["policyReleaseReason"], "NO_APPLICABLE_SUPPORT")
        self.assertEqual(len(episode["counterfactualPolicyPathEvents"]), 2)
        report = build_policy_validation_report([episode], bootstrap_iterations=0)
        self.assertEqual(report["evidenceEligibleEpisodeN"], 1)
        self.assertEqual(report["allApplicableCandidateN"], 0)

    def test_heavy_contested_stage_is_excluded_from_action_cohort(self):
        base = {
            "symbol": "A",
            "signalTimeMs": 1,
            "signalPrice": 100.0,
            "canonicalSignalAnchorStatus": "BOUND_TO_HISTORY",
            "policyObservationTimingStatus": "VALID",
            "policyObservationPriceStatus": "VALID",
            "initialRoleLifecycleStage": "FRESH_UNPROVEN",
            "initialContestationState": "HEAVILY_CONTESTED",
            "initialDesiredDecision": "OBSERVE_ONLY",
            "originalEntryOutcome": {
                "outcomeTrackingStatus": "COMPLETE",
                "firstTouchOutcome": "SL3_BEFORE_TP3",
                "MFE_GE_3_FROM_SIGNAL": False,
            },
            "delayedEntryOutcome": None,
        }
        report = build_policy_validation_report([base], bootstrap_iterations=5)
        fresh = report["hypotheses"]["FRESH_UNPROVEN_FORCE_WATCH"]
        self.assertEqual(fresh["metrics"]["classN"], 0)
        self.assertEqual(
            report["contestationStateDistribution"]["HEAVILY_CONTESTED"], 1
        )

    def test_report_separates_observation_reachability_and_dynamic_failed(self):
        row = {
            "symbol": "A",
            "signalTimeMs": 0,
            "policyObservationLagMs": 0,
            "canonicalSignalAnchorStatus": "BOUND_TO_HISTORY",
            "policyObservationTimingStatus": "VALID",
            "policyObservationPriceStatus": "VALID",
            "initialRoleLifecycleStage": "NEW_ROLE_UNCONFIRMED",
            "initialContestationState": "NORMAL",
            "initialDesiredDecision": "FORCE_WATCH",
            "counterfactualPolicyPathEvents": [
                {
                    "roleLifecycleStage": "NEW_ROLE_UNCONFIRMED",
                    "contestationState": "NORMAL",
                    "selectorOutcome": "SELECTED",
                },
                {
                    "roleLifecycleStage": "FAILED_CURRENT_ROLE",
                    "contestationState": "HEAVILY_CONTESTED",
                    "selectorOutcome": "SELECTED",
                },
                {
                    "roleLifecycleStage": None,
                    "contestationState": "NORMAL",
                    "selectorOutcome": "NO_APPLICABLE_SUPPORT",
                },
            ],
        }
        report = build_policy_validation_report([row], bootstrap_iterations=0)
        self.assertEqual(
            report["observationLevelStageDistribution"],
            {
                "FAILED_CURRENT_ROLE": 1,
                "NEW_ROLE_UNCONFIRMED": 1,
                "NO_SELECTED_STAGE": 1,
            },
        )
        self.assertEqual(
            report["observationLevelContestationStateDistribution"],
            {"HEAVILY_CONTESTED": 1, "NORMAL": 2},
        )
        self.assertEqual(
            report["observationLevelSelectorOutcomeDistribution"],
            {"NO_APPLICABLE_SUPPORT": 1, "SELECTED": 2},
        )
        self.assertTrue(
            report["observationLevelStageReachability"]
            ["FAILED_CURRENT_ROLE"]["reachableBySelector"]
        )
        self.assertEqual(report["dynamicFailedObservationN"], 1)
        self.assertEqual(report["rejectInterventionScope"], "ADMISSION_ONLY")
        self.assertFalse(
            report["dynamicEligibilityLossEvidenceReusableForAdmission"]
        )
        rejected = report["hypotheses"]["FAILED_CURRENT_ROLE_REJECT"]
        self.assertEqual(rejected["sampleSupport"]["classN"], 0)
        self.assertEqual(rejected["rejectInterventionScope"], "ADMISSION_ONLY")
        force_watch = report["hypotheses"][
            "NEW_ROLE_UNCONFIRMED_FORCE_WATCH"
        ]
        self.assertEqual(
            force_watch["primaryEstimand"],
            "PAIRED_FIRST_FORCE_WATCH_BLOCK_VS_DELAYED_ENTRY",
        )
        contextual = force_watch["originalEntryContextualComparators"]
        self.assertEqual(
            contextual["estimandRole"],
            "SECONDARY_NON_PROMOTIONAL_STATIC_CONTEXT",
        )
        self.assertTrue(
            contextual["legacyPassThroughComparator"]["promotionBlocked"]
        )
        self.assertIn(
            "classMfeGe3Rate",
            contextual["allApplicableComparator"]["metrics"],
        )

    def test_dynamic_failed_telemetry_excludes_admission_observation(self):
        row = {
            "symbol": "A",
            "signalTimeMs": 0,
            "policyObservationLagMs": 0,
            "canonicalSignalAnchorStatus": "BOUND_TO_HISTORY",
            "policyObservationTimingStatus": "VALID",
            "policyObservationPriceStatus": "VALID",
            "initialRoleLifecycleStage": "FAILED_CURRENT_ROLE",
            "initialContestationState": "NORMAL",
            "initialDesiredDecision": "REJECT",
            "counterfactualPolicyPathEvents": [{
                "roleLifecycleStage": "FAILED_CURRENT_ROLE",
                "contestationState": "NORMAL",
                "selectorOutcome": "SELECTED",
            }],
        }
        report = build_policy_validation_report([row], bootstrap_iterations=0)
        self.assertEqual(report["dynamicFailedObservationN"], 0)
        self.assertEqual(
            report["hypotheses"]["FAILED_CURRENT_ROLE_REJECT"]
            ["sampleSupport"]["classN"],
            1,
        )

    def test_lagged_first_failed_is_late_telemetry_not_reject_admission(self):
        candidate = self._candidate(
            15 * MINUTE,
            stage="FAILED_CURRENT_ROLE",
            desired="REJECT",
            signal_time_ms=0,
        )
        episode = rebuild_policy_episodes([{
            "effectiveTimeUtc": "1970-01-01T00:15:00+00:00",
            "status": "COMPLETED",
            "candidateObservations": [candidate],
        }], canonical_history={"signals": [{
            "signalId": "M1", "signalTimeMs": 0, "signalPrice": 90.0,
            "lifecycleStatus": "ACTIVE_AT_RANGE_END", "closedAt": None,
        }]})[0]
        self.assertEqual(episode["policyObservationLagMs"], 15 * MINUTE)
        report = build_policy_validation_report([episode], bootstrap_iterations=0)
        rejected = report["hypotheses"]["FAILED_CURRENT_ROLE_REJECT"]
        self.assertEqual(rejected["sampleSupport"]["classN"], 0)
        self.assertEqual(report["allApplicableCandidateN"], 0)
        self.assertEqual(report["admissionEvidenceEligibleEpisodeN"], 0)
        self.assertEqual(report["excludedLaggedAdmissionObservationN"], 1)
        self.assertEqual(
            report["admissionEvidenceExclusionReasonCounts"]
            ["LAGGED_FIRST_OBSERVATION_NOT_ADMISSION"],
            1,
        )
        self.assertEqual(report["lateDiscoveredFailedObservationN"], 1)
        self.assertEqual(report["postAdmissionDynamicFailedObservationN"], 0)
        self.assertEqual(report["dynamicOrLateFailedObservationN"], 1)
        self.assertEqual(report["dynamicFailedObservationN"], 1)

    def test_exact_first_failed_is_reject_admission_evidence(self):
        candidate = self._candidate(
            0,
            stage="FAILED_CURRENT_ROLE",
            desired="REJECT",
            signal_time_ms=0,
        )
        episode = rebuild_policy_episodes([{
            "effectiveTimeUtc": "1970-01-01T00:00:00+00:00",
            "status": "COMPLETED",
            "candidateObservations": [candidate],
        }], canonical_history={"signals": [{
            "signalId": "M1", "signalTimeMs": 0, "signalPrice": 90.0,
            "lifecycleStatus": "ACTIVE_AT_RANGE_END", "closedAt": None,
        }]})[0]
        self.assertEqual(episode["policyObservationLagMs"], 0)
        report = build_policy_validation_report([episode], bootstrap_iterations=0)
        rejected = report["hypotheses"]["FAILED_CURRENT_ROLE_REJECT"]
        self.assertEqual(rejected["sampleSupport"]["classN"], 1)
        self.assertEqual(report["allApplicableCandidateN"], 1)
        self.assertEqual(report["admissionEvidenceEligibleEpisodeN"], 1)
        self.assertEqual(report["excludedLaggedAdmissionObservationN"], 0)
        self.assertEqual(report["lateDiscoveredFailedObservationN"], 0)
        self.assertEqual(report["dynamicOrLateFailedObservationN"], 0)

    def test_live_report_can_defer_expensive_cluster_bootstrap(self):
        report = build_policy_validation_report([], bootstrap_iterations=0)
        self.assertEqual(
            report["clusteredBootstrapStatus"],
            "DEFERRED_TO_BATCH_OR_UNTOUCHED_VALIDATION",
        )
        self.assertIsNone(
            report["hypotheses"]["FRESH_UNPROVEN_FORCE_WATCH"][
                "clusteredBootstrap"
            ]
        )

    def test_evaluator_marks_partial_market_window_censored(self):
        episode = {
            "symbol": "A",
            "signalTimeMs": 0,
            "signalPrice": 100.0,
            "firstPolicyPassAtMs": 15 * MINUTE,
            "firstHypotheticalEntryAtMs": 15 * MINUTE,
            "firstHypotheticalEntryPrice": 100.0,
            "releaseObservationCensoring": None,
        }
        evaluated = evaluate_policy_episodes(
            [episode],
            server_time_ms=10 * FOUR_HOURS_MS,
            candle_provider=lambda *_: candles(0, count=2),
        )[0]
        self.assertEqual(
            evaluated["counterfactualOutcomeStatus"], "POLICY_OUTCOME_CENSORED"
        )

    def test_non_grid_force_watch_entry_requires_intrabar_market_data(self):
        non_grid = 15 * MINUTE + 1_000
        outcome = evaluate_original_and_delayed({
            "signalTimeMs": 15 * MINUTE,
            "signalPrice": 100.0,
            "firstForceWatchBlockAtMs": non_grid,
            "firstForceWatchBlockPrice": 100.0,
            "firstPolicyPassAtMs": non_grid + 15 * MINUTE,
            "firstHypotheticalEntryAtMs": non_grid + 15 * MINUTE,
            "firstHypotheticalEntryPrice": 100.0,
        }, candles(15 * MINUTE, count=20))
        baseline = outcome["forceWatchBaselineOutcome"]
        delayed = outcome["delayedEntryOutcome"]
        self.assertEqual(
            baseline["pathDataQualityReason"],
            "NON_GRID_ENTRY_REQUIRES_INTRABAR_MARKET_DATA",
        )
        self.assertEqual(
            baseline["causalPathResolutionStatus"],
            "INTRABAR_MARKET_DATA_REQUIRED",
        )
        self.assertFalse(baseline["liveEvidenceEligible"])
        self.assertEqual(
            delayed["outcomeTrackingStatus"], "POLICY_OUTCOME_CENSORED"
        )
        self.assertIsNone(baseline["expectedCandleCount"])

    def test_non_grid_force_watch_is_reported_as_promotion_blocked(self):
        row = {
            "symbol": "A", "signalTimeMs": 0,
            "canonicalSignalAnchorStatus": "BOUND_TO_HISTORY",
            "policyObservationTimingStatus": "VALID",
            "policyObservationPriceStatus": "VALID",
            "initialRoleLifecycleStage": "NEW_ROLE_UNCONFIRMED",
            "initialContestationState": "NORMAL",
            "initialDesiredDecision": "FORCE_WATCH",
            "firstForceWatchBlockAtMs": 1_000,
            "roleLifecycleStageAtFirstForceWatchBlock": (
                "NEW_ROLE_UNCONFIRMED"
            ),
            "counterfactualPolicyPathEvents": [{
                "roleLifecycleStage": "NEW_ROLE_UNCONFIRMED",
                "contestationState": "NORMAL", "selectorOutcome": "SELECTED",
            }],
        }
        report = build_policy_validation_report([row], bootstrap_iterations=0)
        self.assertEqual(report["nonGridForceWatchEntryN"], 1)
        self.assertEqual(
            report["nonGridForceWatchEvidenceStatus"],
            "BLOCKED_INTRABAR_MARKET_DATA_REQUIRED",
        )
        self.assertFalse(report["nonGridForceWatchPromotionAllowed"])

    def test_live_path_is_durable_idempotent_and_closes_from_canonical_history(self):
        first = self._candidate(
            15 * MINUTE,
            stage="NEW_ROLE_UNCONFIRMED",
            desired="FORCE_WATCH",
            signal_time_ms=15 * MINUTE,
        )
        first["candidateObservationTimeMs"] = 15 * MINUTE
        history = {"signals": [{
            "signalId": "M1",
            "signalTimeMs": 15 * MINUTE,
            "signalPrice": 90.0,
            "lifecycleStatus": "ACTIVE",
            "closedAt": None,
        }]}
        episodes = update_live_policy_episodes(
            [first], canonical_history=history, evaluation_time_ms=15 * MINUTE
        )
        self.assertEqual(len(episodes), 1)
        self.assertEqual(episodes[0]["canonicalSignalAnchorStatus"], "BOUND_TO_HISTORY")
        replayed = update_live_policy_episodes(
            [first], canonical_history=history, persisted_episodes=episodes,
            evaluation_time_ms=15 * MINUTE,
        )
        self.assertEqual(len(replayed[0]["counterfactualPolicyPathEvents"]), 1)

        second = self._candidate(
            30 * MINUTE,
            stage="NEW_ROLE_CONFIRMED",
            desired="PASS",
            signal_time_ms=15 * MINUTE,
            raw="CONFIRMED",
        )
        second["candidateObservationTimeMs"] = 30 * MINUTE
        history["signals"][0].update({
            "lifecycleStatus": "EXPIRED",
            "closedAt": "1970-01-01T00:45:00+00:00",
        })
        closed = update_live_policy_episodes(
            [second], canonical_history=history, persisted_episodes=replayed,
            evaluation_time_ms=30 * MINUTE,
        )[0]
        self.assertEqual(closed["firstHypotheticalEntryAtMs"], 30 * MINUTE)
        self.assertEqual(closed["lifecycleClosedAtMs"], 45 * MINUTE)

    def test_live_outcome_waits_for_path_and_maturity(self):
        active = {
            "policyEpisodeId": "P1",
            "symbol": "A",
            "signalTimeMs": 0,
            "signalPrice": 100.0,
            "firstHypotheticalEntryAtMs": None,
            "lifecycleClosedAtMs": None,
            "initialDesiredDecision": "FORCE_WATCH",
        }
        provider_calls = []
        pending = evaluate_live_policy_episodes(
            [active], server_time_ms=10 * FOUR_HOURS_MS,
            candle_provider=lambda *args: provider_calls.append(args),
        )[0]
        self.assertEqual(pending["counterfactualOutcomeStatus"], "PENDING_POLICY_PATH")
        self.assertEqual(provider_calls, [])
        active.update({
            "firstHypotheticalEntryAtMs": 15 * MINUTE,
            "firstHypotheticalEntryPrice": 100.0,
        })
        immature = evaluate_live_policy_episodes(
            [active], server_time_ms=30 * MINUTE,
            candle_provider=lambda *args: provider_calls.append(args),
        )[0]
        self.assertEqual(
            immature["counterfactualOutcomeStatus"], "PENDING_OUTCOME_WINDOW"
        )
        self.assertEqual(provider_calls, [])

    def test_live_outcome_keeps_any_unentered_active_path_pending(self):
        active_pass_watch = {
            "policyEpisodeId": "P-PASS-WATCH",
            "symbol": "A",
            "signalTimeMs": 0,
            "signalPrice": 100.0,
            "firstHypotheticalEntryAtMs": None,
            "lifecycleClosedAtMs": None,
            "initialDesiredDecision": "PASS",
        }
        provider_calls = []
        pending = evaluate_live_policy_episodes(
            [active_pass_watch],
            server_time_ms=10 * FOUR_HOURS_MS,
            candle_provider=lambda *args: provider_calls.append(args),
        )[0]
        self.assertEqual(
            pending["counterfactualOutcomeStatus"], "PENDING_POLICY_PATH"
        )
        self.assertEqual(provider_calls, [])

    def test_active_admission_reject_tracks_original_after_four_hours(self):
        active_reject = {
            "policyEpisodeId": "P-ACTIVE-REJECT",
            "symbol": "A",
            "signalTimeMs": 0,
            "signalPrice": 100.0,
            "firstForceWatchBlockAtMs": None,
            "firstHypotheticalEntryAtMs": None,
            "lifecycleClosedAtMs": None,
            "initialDesiredDecision": "REJECT",
            "releaseObservationCensoring": None,
            "entryObservationCensoring": None,
        }
        series = candles(0, count=17)
        series[1]["high"] = 104.0
        evaluated = evaluate_live_policy_episodes(
            [active_reject],
            server_time_ms=10 * FOUR_HOURS_MS,
            candle_provider=lambda *_: series,
        )[0]
        self.assertEqual(evaluated["counterfactualOutcomeStatus"], "COMPLETE")
        self.assertIsNone(evaluated["lifecycleClosedAtMs"])
        original = evaluated["originalEntryOutcome"]
        self.assertEqual(original["outcomeTrackingStatus"], "COMPLETE")
        self.assertGreaterEqual(original["MFE_FROM_SIGNAL"], 3.0)
        self.assertIsNotNone(original["MAE_FROM_SIGNAL"])
        self.assertTrue(original["TP3_BEFORE_SL3_FROM_SIGNAL"])
        self.assertIsNone(evaluated["delayedEntryOutcome"])

    def test_live_complete_reuse_is_invalidated_when_path_anchor_changes(self):
        row = {
            "policyEpisodeId": "P-ANCHOR-CHANGE",
            "symbol": "A",
            "signalTimeMs": 0,
            "signalPrice": 100.0,
            "firstForceWatchBlockAtMs": 15 * MINUTE,
            "firstForceWatchBlockPrice": 100.0,
            "firstPolicyPassAtMs": None,
            "firstHypotheticalEntryAtMs": None,
            "firstHypotheticalEntryPrice": None,
            "lifecycleClosedAtMs": 30 * MINUTE,
            "wouldNeverReleaseWithinLifecycle": True,
            "wouldNeverEnterWithinLifecycle": True,
            "releaseObservationCensoring": None,
            "entryObservationCensoring": None,
        }
        stale = {
            **row,
            "firstForceWatchBlockAtMs": None,
            "firstForceWatchBlockPrice": None,
            "counterfactualOutcomeStatus": "COMPLETE",
            "originalEntryOutcome": {"outcomeTrackingStatus": "COMPLETE"},
        }
        provider_calls = []

        def provider(*args):
            provider_calls.append(args)
            return candles(0, count=17)

        evaluated = evaluate_live_policy_episodes(
            [row],
            prior_evaluated_episodes=[stale],
            server_time_ms=10 * FOUR_HOURS_MS,
            candle_provider=provider,
        )[0]
        self.assertEqual(len(provider_calls), 1)
        self.assertEqual(evaluated["counterfactualOutcomeStatus"], "COMPLETE")


if __name__ == "__main__":
    unittest.main()
