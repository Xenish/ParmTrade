import copy
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import main
from main import build_initial_snapshot, create_outcome_contract, rebuild_batch_lifecycle
from long_entry_policy.canonical import build_candidate_observation
from long_entry_policy.prod4 import build_prod4_candidate_contract
from long_entry_policy.lifecycle import (
    apply_long_lifecycle_step,
    long_live_store_identity,
)
from post_entry_research.config import DEFAULT_POST_ENTRY_CONFIG
from post_entry_research.registration import register_main_lifecycles_from_timeline
from post_entry_research.tracker import PostEntryTrackerRepository


def _candidate(*, eligible=True, time_ms=1, status="CONFIRMED"):
    item = {
        "symbol": "TESTUSDT",
        "signalTimeMs": time_ms,
        "signalStatus": status,
        "signalPrice": 100.0,
        "analysisPrice": 100.0,
        "longEligibility": {
            "eligible": eligible,
            "rejectionReasons": [] if eligible else ["PROD_4:PathExtreme"],
        },
    }
    return build_candidate_observation(item)


def _canonical_scanner_candidate(*, eligible):
    item = {
        "symbol": "TESTUSDT",
        "signalCandleOpenTime": 0,
        "signalCandleCloseTime": 899_999,
        "signalStatus": "CONFIRMED",
        "score": 80,
        "setupType": "MOMENTUM_BELOW_RESISTANCE",
        "positioningScenario": "MIXED_POSITIONING",
        "analysisPrice": 100.0,
        "signalPrice": 100.0,
        "currentPrice": 100.0,
        "dataQuality": "COMPLETE",
        "signalDirection": "LONG",
        "longEligibility": {
            "consumerScope": "LONG_ENTRY_ONLY",
            "eligible": eligible,
            "rejectionReasons": [] if eligible else ["PROD_4:PathExtreme"],
        },
        "candidateVisibility": {
            "rawCandidate": True,
            "longSignalVisible": eligible,
            "researchVisible": True,
            "reverseShortVisible": True,
        },
    }
    item.update(create_outcome_contract(item["signalCandleCloseTime"]))
    return item


def _prod4_switch_candidate(*, enforcement_enabled):
    item = _canonical_scanner_candidate(eligible=True)
    item.update(build_prod4_candidate_contract({
        "priceChange45mPct": 4.0,
        "rolling1hMomentumDelta30mPctPoints": -1.0,
    }, enforcement_enabled=enforcement_enabled))
    return item


class LongLifecycleIsolationTests(unittest.TestCase):
    def test_analysis_time_is_per_evaluation_identity_with_stable_signal_anchor(self):
        base = {
            "symbol": "TESTUSDT",
            "signalTimeMs": 1_000,
            "signalPrice": 100.0,
            "analysisPrice": 101.0,
            "signalStatus": "CONFIRMED",
            "longEligibility": {"eligible": True, "rejectionReasons": []},
        }
        first = build_candidate_observation({**base, "analysisTimeMs": 2_000})
        second = build_candidate_observation({**base, "analysisTimeMs": 3_000})
        self.assertEqual(first["candidateObservationTimeMs"], 2_000)
        self.assertEqual(second["candidateObservationTimeMs"], 3_000)
        self.assertEqual(first["candidateObservationTimeSource"], "ANALYSIS_TIME")
        self.assertTrue(first["candidateObservationEvidenceEligible"])
        self.assertNotEqual(
            first["candidateObservationId"], second["candidateObservationId"]
        )
        self.assertEqual(first["marketEpisodeSignalTimeMs"], None)

    def test_explicit_observation_time_wins_over_analysis_time(self):
        candidate = build_candidate_observation({
            "symbol": "TESTUSDT",
            "candidateObservationTimeMs": 4_000,
            "analysisTimeMs": 5_000,
            "signalTimeMs": 1_000,
            "signalPrice": 100.0,
        })
        self.assertEqual(candidate["candidateObservationTimeMs"], 4_000)
        self.assertEqual(
            candidate["candidateObservationTimeSource"],
            "EXPLICIT_CANDIDATE_OBSERVATION_TIME",
        )

    def test_legacy_signal_time_fallback_is_evidence_ineligible(self):
        candidate = build_candidate_observation({
            "symbol": "TESTUSDT", "signalTimeMs": 1_000,
            "signalPrice": 100.0,
        })
        self.assertEqual(
            candidate["candidateObservationTimeSource"], "LEGACY_SIGNAL_TIME"
        )
        self.assertFalse(candidate["candidateObservationEvidenceEligible"])

    def test_canonical_rebinding_preserves_per_evaluation_observation_identity(self):
        source = _candidate(time_ms=1)
        observation_id = source["candidateObservationId"]
        source["signalTimeMs"] = 999
        rebound = build_candidate_observation(
            source,
            canonical_lifecycle={"signalId": "MARKET-1", "signalTimeMs": 0},
        )
        self.assertEqual(rebound["candidateObservationId"], observation_id)
        self.assertEqual(rebound["candidateObservationTimeMs"], 1)
        self.assertEqual(rebound["marketEpisodeId"], "MARKET-1")
        self.assertEqual(rebound["marketEpisodeSignalTimeMs"], 0)

    def test_reject_t0_then_admit_t30_anchors_long_entry_at_observation(self):
        t0 = 1_700_000_000_000
        t30 = t0 + 30 * 60_000
        market_episode = {"signalId": "MARKET-T0", "signalTimeMs": t0}
        rejected = build_candidate_observation({
            "symbol": "TESTUSDT",
            "signalTimeMs": t0,
            "signalStatus": "CONFIRMED",
            "signalPrice": 100.0,
            "analysisPrice": 100.0,
            "longEligibility": {
                "eligible": False,
                "rejectionReasons": ["PROD_4:PathExtreme"],
            },
        }, canonical_lifecycle=market_episode)
        eligible = build_candidate_observation({
            "symbol": "TESTUSDT",
            "signalTimeMs": t30,
            "signalStatus": "CONFIRMED",
            "signalPrice": 100.0,
            "analysisPrice": 103.0,
            "longEligibility": {"eligible": True, "rejectionReasons": []},
        }, canonical_lifecycle=market_episode)
        # Simulate live canonical rebinding: the market episode keeps T0 while
        # the immutable observation identity/time remains the T+30 evaluation.
        eligible["signalTimeMs"] = t0

        state, history = {}, {"signals": []}
        rejected_output, _ = apply_long_lifecycle_step(
            state,
            history,
            [rejected],
            datetime.fromtimestamp(t0 / 1000, timezone.utc),
        )
        self.assertEqual(rejected_output, [])
        admitted, events = apply_long_lifecycle_step(
            state,
            history,
            [eligible],
            datetime.fromtimestamp(t30 / 1000, timezone.utc),
        )

        self.assertEqual(len(admitted), 1)
        record = history["signals"][0]
        admitted_at = datetime.fromtimestamp(
            t30 / 1000, timezone.utc
        ).isoformat(timespec="seconds")
        self.assertEqual(record["longSignalId"], f"LONG_ENTRY_V1:TESTUSDT:{t30}")
        self.assertEqual(record["admissionTimeMs"], t30)
        self.assertEqual(record["entryTimeMs"], t30)
        self.assertEqual(record["admittedAt"], admitted_at)
        self.assertEqual(record["firstSeenAt"], admitted_at)
        self.assertEqual(record["entryPrice"], 103.0)
        self.assertEqual(record["marketEpisodeId"], "MARKET-T0")
        self.assertEqual(record["marketEpisodeSignalTimeMs"], t0)
        self.assertEqual(record["initialSnapshot"]["signalTimeMs"], t0)
        self.assertEqual(
            record["initialSnapshot"]["candidateObservationTimeMs"], t30
        )
        self.assertEqual(events[0]["event"], "NEW")
        self.assertEqual(record["events"][0]["time"], admitted_at)

    def test_long_admission_rejects_missing_observation_timestamp(self):
        candidate = {
            "symbol": "TESTUSDT",
            "signalTimeMs": 123,
            "signalStatus": "CONFIRMED",
            "analysisPrice": 100.0,
            "longEligibility": {"eligible": True},
        }
        state, history = {}, {"signals": []}
        with self.assertRaisesRegex(ValueError, "candidateObservationTimeMs"):
            apply_long_lifecycle_step(
                state,
                history,
                [candidate],
                "2026-08-13T00:00:00+00:00",
            )
        self.assertEqual(state, {})
        self.assertEqual(history["signals"], [])

    def test_reject_does_not_mutate_or_delete_canonical_candidate(self):
        candidate = _candidate(eligible=False)
        before = copy.deepcopy(candidate)
        state, history = {}, {"signals": []}
        results, events = apply_long_lifecycle_step(
            state, history, [candidate], "2026-08-13T00:00:00+00:00"
        )
        self.assertEqual(candidate, before)
        self.assertEqual(results, [])
        self.assertEqual(events, [])
        self.assertEqual(history["signals"], [])
        self.assertTrue(candidate["reverseShortEligibility"]["sourceUniverseEligible"])

    def test_explicit_filter_hit_closes_long_immediately_only(self):
        state, history = {}, {"signals": []}
        raw = _candidate(eligible=True, time_ms=1)
        opened, _ = apply_long_lifecycle_step(
            state, history, [raw], "2026-08-13T00:00:00+00:00"
        )
        market_episode = opened[0]["marketEpisodeId"]
        rejected = _candidate(eligible=False, time_ms=2)
        closed, events = apply_long_lifecycle_step(
            state, history, [rejected], "2026-08-13T00:15:00+00:00"
        )
        self.assertEqual(closed, [])
        self.assertEqual(events[0]["event"], "LONG_ELIGIBILITY_REJECTED")
        self.assertEqual(history["signals"][0]["lifecycleStatus"], "REJECTED")
        self.assertEqual(history["signals"][0]["marketEpisodeSignalTimeMs"], 1)
        self.assertEqual(raw["marketEpisodeId"], market_episode)
        self.assertTrue(rejected["candidateVisibility"]["reverseShortVisible"])

    def test_absence_grace_and_uncertain_are_separate_from_reject(self):
        state, history = {}, {"signals": []}
        apply_long_lifecycle_step(
            state, history, [_candidate()], "2026-08-13T00:00:00+00:00"
        )
        apply_long_lifecycle_step(
            state, history, [], "2026-08-13T00:15:00+00:00",
            {"TESTUSDT"}, continuity_grace_steps=0,
        )
        self.assertIn("TESTUSDT", state)
        _, events = apply_long_lifecycle_step(
            state, history, [], "2026-08-13T00:30:00+00:00",
            continuity_grace_steps=0,
        )
        self.assertEqual(events[0]["event"], "EXPIRED")

    def test_role_cap_changes_effective_status_without_mutating_raw(self):
        item = _candidate(status="CONFIRMED")
        item["marketStructureRolePolicy"] = {
            "effectiveSignalStatus": "WATCH"
        }
        state, history = {}, {"signals": []}
        output, _ = apply_long_lifecycle_step(
            state, history, [item], "2026-08-13T00:00:00+00:00"
        )
        self.assertEqual(output[0]["rawSignalStatus"], "CONFIRMED")
        self.assertEqual(output[0]["effectiveSignalStatus"], "WATCH")
        self.assertEqual(item["signalStatus"], "CONFIRMED")

    def test_live_long_state_and_history_persist_strict_identity_headers(self):
        candidate = _candidate(eligible=True)
        candidate["signalId"] = "CANONICAL-1"
        with TemporaryDirectory() as temporary, \
             patch("main.STATE_PATH", Path(temporary) / "state.json"), \
             patch("main.HISTORY_PATH", Path(temporary) / "history.json"):
            main.update_long_signal_lifecycle(
                [candidate], "2026-08-13T00:00:00+00:00"
            )
            state_store = json.loads(
                (Path(temporary) / "long_scanner_state.json").read_text()
            )
            history_store = json.loads(
                (Path(temporary) / "long_signal_history.json").read_text()
            )
        expected = long_live_store_identity()
        for field, value in expected.items():
            self.assertEqual(state_store[field], value)
            self.assertEqual(history_store[field], value)
        self.assertEqual(state_store["storeKind"], "STATE")
        self.assertEqual(history_store["storeKind"], "HISTORY")
        self.assertIn("TESTUSDT", state_store["state"])
        self.assertEqual(len(history_store["signals"]), 1)

    def test_live_long_store_missing_identity_fails_without_rewrite(self):
        candidate = _candidate(eligible=True)
        with TemporaryDirectory() as temporary, \
             patch("main.STATE_PATH", Path(temporary) / "state.json"), \
             patch("main.HISTORY_PATH", Path(temporary) / "history.json"):
            state_path = Path(temporary) / "long_scanner_state.json"
            history_path = Path(temporary) / "long_signal_history.json"
            state_path.write_text('{"state":{}}', encoding="utf-8")
            history_path.write_text('{"signals":[]}', encoding="utf-8")
            before_state = state_path.read_bytes()
            before_history = history_path.read_bytes()
            with self.assertRaisesRegex(ValueError, "identity"):
                main.update_long_signal_lifecycle(
                    [candidate], "2026-08-13T00:00:00+00:00"
                )
            self.assertEqual(state_path.read_bytes(), before_state)
            self.assertEqual(history_path.read_bytes(), before_history)

    def test_live_long_store_mismatch_fails_before_lifecycle_mutation(self):
        candidate = _candidate(eligible=True)
        with TemporaryDirectory() as temporary, \
             patch("main.STATE_PATH", Path(temporary) / "state.json"), \
             patch("main.HISTORY_PATH", Path(temporary) / "history.json"):
            main.update_long_signal_lifecycle(
                [candidate], "2026-08-13T00:00:00+00:00"
            )
            state_path = Path(temporary) / "long_scanner_state.json"
            history_path = Path(temporary) / "long_signal_history.json"
            state_store = json.loads(state_path.read_text())
            state_store["prod4ManifestHash"] = "MISMATCH"
            state_path.write_text(json.dumps(state_store), encoding="utf-8")
            before_state = state_path.read_bytes()
            before_history = history_path.read_bytes()
            with self.assertRaisesRegex(ValueError, "prod4ManifestHash"):
                main.update_long_signal_lifecycle(
                    [candidate], "2026-08-13T00:15:00+00:00"
                )
            self.assertEqual(state_path.read_bytes(), before_state)
            self.assertEqual(history_path.read_bytes(), before_history)

    def test_live_long_store_rejects_switch_transition_without_rewrite(self):
        candidate = _candidate(eligible=True)
        with TemporaryDirectory() as temporary, \
             patch("main.STATE_PATH", Path(temporary) / "state.json"), \
             patch("main.HISTORY_PATH", Path(temporary) / "history.json"), \
             patch.object(main, "PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED", True):
            main.update_long_signal_lifecycle(
                [candidate], "2026-08-13T00:00:00+00:00"
            )
            state_path = Path(temporary) / "long_scanner_state.json"
            history_path = Path(temporary) / "long_signal_history.json"
            before_state = state_path.read_bytes()
            before_history = history_path.read_bytes()
            with patch.object(
                main, "PROD_4_LONG_ENTRY_ENFORCEMENT_ENABLED", False
            ):
                with self.assertRaisesRegex(
                    ValueError, "prod4EnforcementEnabled"
                ):
                    main.update_long_signal_lifecycle(
                        [candidate], "2026-08-13T00:15:00+00:00"
                    )
            self.assertEqual(state_path.read_bytes(), before_state)
            self.assertEqual(history_path.read_bytes(), before_history)

    def test_canonical_initial_snapshot_persists_long_suppression_sidecars(self):
        candidate = _candidate(eligible=False)
        candidate.update({
            "prod4FeatureContext": {"rolling1hMomentumDelta30mPctPoints": -1.5},
            "prod4Evaluation": {
                "consumerScope": "LONG_ENTRY_ONLY",
                "fourFilterFlag": True,
                "filtersTriggered": ["PathExtreme"],
            },
            "longSuppressionContext": {
                "wasLongFiltered": True,
                "filteredByProd4": True,
                "filteredByRolePolicy": False,
                "filtersTriggered": ["PathExtreme"],
            },
        })
        snapshot = build_initial_snapshot(candidate)
        self.assertEqual(snapshot["longEligibility"], candidate["longEligibility"])
        self.assertEqual(snapshot["prod4Evaluation"], candidate["prod4Evaluation"])
        self.assertEqual(
            snapshot["longSuppressionContext"], candidate["longSuppressionContext"]
        )
        self.assertTrue(snapshot["candidateVisibility"]["reverseShortVisible"])
        self.assertTrue(snapshot["reverseShortEligibility"]["sourceUniverseEligible"])
        self.assertTrue(snapshot["isolationInvariants"]["postEntryTrackingContinues"])
        metadata_ref = snapshot["modelMetadataRef"]
        self.assertEqual(
            metadata_ref["candidateObservationVersion"],
            main.CANDIDATE_OBSERVATION_VERSION,
        )
        self.assertEqual(
            metadata_ref["prod4ManifestHash"],
            main.PROD_4_FILTER_MANIFEST_HASH,
        )
        self.assertEqual(
            metadata_ref["longLifecycleVersion"],
            main.LONG_LIFECYCLE_VERSION,
        )

    def test_legacy_initial_snapshot_does_not_gain_absent_prod4_fields(self):
        snapshot = build_initial_snapshot({})
        self.assertNotIn("prod4Evaluation", snapshot)
        self.assertNotIn("longEligibility", snapshot)
        self.assertNotIn("longSuppressionContext", snapshot)
        for field in (
            "candidateObservationVersion", "prod4ManifestHash",
            "longLifecycleVersion", "roleLifecycleKernelVersion",
            "rolePolicySemanticManifestHash",
        ):
            self.assertNotIn(field, snapshot["modelMetadataRef"])

    def test_prod4_toggle_does_not_change_canonical_or_post_entry_universe(self):
        runs = {}
        for enforcement_enabled in (True, False):
            timeline = [{
                "effectiveTimeUtc": "2026-08-13T00:00:00+00:00",
                "status": "COMPLETED",
                "matchedResults": [_prod4_switch_candidate(
                    enforcement_enabled=enforcement_enabled
                )],
                "uncertainSymbols": [],
            }]
            _, canonical_history = rebuild_batch_lifecycle(timeline)
            repository = PostEntryTrackerRepository(DEFAULT_POST_ENTRY_CONFIG)
            registration = register_main_lifecycles_from_timeline(
                timeline, repository, DEFAULT_POST_ENTRY_CONFIG
            )
            observation = timeline[0]["candidateObservations"][0]
            runs[enforcement_enabled] = {
                "canonicalIdentity": {
                    key: canonical_history["signals"][0].get(key)
                    for key in (
                        "signalId", "symbol", "signalDirection", "signalTimeMs",
                        "signalPrice", "outcomeTrackingStatus",
                    )
                },
                "candidateObservationId": observation["candidateObservationId"],
                "marketEpisodeId": observation["marketEpisodeId"],
                "reverseShortEligible": observation["reverseShortEligibility"],
                "postEntryRegistration": [item.to_dict() for item in registration],
                "postEntryTrackerBytes": json.dumps(
                    [item.to_dict() for item in repository.all()],
                    sort_keys=True, separators=(",", ":"),
                ).encode("utf-8"),
                "canonicalCount": len(canonical_history["signals"]),
                "observationCount": len(timeline[0]["candidateObservations"]),
                "longCount": len(timeline[0]["longLifecycleResults"]),
                "views": copy.deepcopy(timeline[0]["views"]),
            }

        enforced, fail_open = runs[True], runs[False]
        self.assertEqual(enforced["canonicalIdentity"], fail_open["canonicalIdentity"])
        self.assertEqual(
            enforced["candidateObservationId"], fail_open["candidateObservationId"]
        )
        self.assertEqual(enforced["marketEpisodeId"], fail_open["marketEpisodeId"])
        self.assertEqual(
            enforced["postEntryRegistration"], fail_open["postEntryRegistration"]
        )
        self.assertEqual(
            enforced["postEntryTrackerBytes"], fail_open["postEntryTrackerBytes"]
        )
        self.assertEqual((enforced["canonicalCount"], fail_open["canonicalCount"]), (1, 1))
        self.assertEqual((enforced["observationCount"], fail_open["observationCount"]), (1, 1))
        self.assertEqual((enforced["longCount"], fail_open["longCount"]), (0, 1))
        self.assertEqual(
            enforced["views"]["rawCandidates"],
            fail_open["views"]["rawCandidates"],
        )
        self.assertEqual(
            enforced["views"]["reverseShortSourceResults"],
            fail_open["views"]["reverseShortSourceResults"],
        )
        self.assertNotEqual(
            enforced["views"]["longEntryResults"],
            fail_open["views"]["longEntryResults"],
        )
        self.assertTrue(fail_open["reverseShortEligible"]["sourceUniverseEligible"])


if __name__ == "__main__":
    unittest.main()
