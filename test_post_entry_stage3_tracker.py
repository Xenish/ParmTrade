import unittest

from post_entry_research.config import DEFAULT_POST_ENTRY_CONFIG, PostEntryConfig
from post_entry_research.models import build_lifecycle_plan
from post_entry_research.registration import (
    REGISTRATION_ALREADY_REGISTERED, REGISTRATION_REGISTERED,
    REGISTRATION_SKIPPED_CANDIDATE_VARIANT, REGISTRATION_SKIPPED_DISABLED,
    REGISTRATION_SKIPPED_NOT_LONG, REGISTRATION_SKIPPED_NOT_NEW,
    SOURCE_CANDIDATE_VARIANT, register_post_entry_lifecycle,
)
from post_entry_research.tracker import (
    ACK_ALREADY_COMPLETED, ACK_COMPLETED, InvalidSnapshotAcknowledgement,
    PostEntryTrackerRepository, PostEntryTrackerState, TrackerIdentityConflict,
    TRACKER_ACTIVE, TRACKER_COMPLETED, TRACKER_INCOMPLETE,
)

ENTRY = 1785947400000


def lifecycle(*, lifecycle_id="TESTUSDT-1785947400000", symbol="TESTUSDT",
              event="NEW", direction="LONG", entry_time=ENTRY, entry_price=100.0,
              quality="COMPLETE"):
    return {
        "signalId": lifecycle_id,
        "symbol": symbol,
        "signalEvent": event,
        "signalDirection": direction,
        "signalTimeMs": entry_time,
        "signalPrice": entry_price,
        "dataQuality": quality,
    }


class RegistrationTest(unittest.TestCase):
    def test_new_long_registers_and_uses_stage1_plan(self):
        repo = PostEntryTrackerRepository()
        result = register_post_entry_lifecycle(lifecycle(), repo)
        self.assertEqual(result.status, REGISTRATION_REGISTERED)
        tracker = repo.get("TESTUSDT-1785947400000")
        self.assertEqual(tracker.status, TRACKER_ACTIVE)
        self.assertEqual(len(tracker.plan.planned_snapshot_times_ms), 17)
        self.assertEqual(tracker.plan.planned_snapshot_times_ms[0], ENTRY)
        self.assertEqual(tracker.plan.planned_snapshot_times_ms[-1], ENTRY + 240 * 60_000)

    def test_non_new_events_do_not_register(self):
        for event in ("UPDATED", "UPGRADED", "DOWNGRADED", "UNCHANGED", "EXPIRED"):
            with self.subTest(event=event):
                repo = PostEntryTrackerRepository()
                result = register_post_entry_lifecycle(lifecycle(event=event), repo)
                self.assertEqual(result.status, REGISTRATION_SKIPPED_NOT_NEW)
                self.assertEqual(len(repo), 0)

    def test_expired_event_does_not_cancel_existing_tracker(self):
        repo = PostEntryTrackerRepository()
        register_post_entry_lifecycle(lifecycle(), repo)
        result = register_post_entry_lifecycle(lifecycle(event="EXPIRED"), repo)
        self.assertEqual(result.status, REGISTRATION_SKIPPED_NOT_NEW)
        self.assertEqual(repo.get("TESTUSDT-1785947400000").status, TRACKER_ACTIVE)

    def test_candidate_variant_new_does_not_register(self):
        repo = PostEntryTrackerRepository()
        result = register_post_entry_lifecycle(
            lifecycle(), repo, source_kind=SOURCE_CANDIDATE_VARIANT
        )
        self.assertEqual(result.status, REGISTRATION_SKIPPED_CANDIDATE_VARIANT)
        self.assertEqual(len(repo), 0)

    def test_short_new_does_not_register(self):
        repo = PostEntryTrackerRepository()
        result = register_post_entry_lifecycle(lifecycle(direction="SHORT"), repo)
        self.assertEqual(result.status, REGISTRATION_SKIPPED_NOT_LONG)
        self.assertEqual(len(repo), 0)

    def test_partial_new_is_still_registered(self):
        repo = PostEntryTrackerRepository()
        result = register_post_entry_lifecycle(lifecycle(quality="PARTIAL"), repo)
        self.assertEqual(result.status, REGISTRATION_REGISTERED)

    def test_duplicate_same_identity_is_idempotent(self):
        repo = PostEntryTrackerRepository()
        self.assertEqual(register_post_entry_lifecycle(lifecycle(), repo).status, REGISTRATION_REGISTERED)
        self.assertEqual(register_post_entry_lifecycle(lifecycle(), repo).status, REGISTRATION_ALREADY_REGISTERED)
        self.assertEqual(len(repo), 1)

    def test_same_lifecycle_different_entry_price_is_conflict(self):
        repo = PostEntryTrackerRepository()
        register_post_entry_lifecycle(lifecycle(), repo)
        with self.assertRaises(TrackerIdentityConflict):
            register_post_entry_lifecycle(lifecycle(entry_price=101), repo)

    def test_same_lifecycle_changed_direction_is_conflict(self):
        repo = PostEntryTrackerRepository()
        register_post_entry_lifecycle(lifecycle(), repo)
        with self.assertRaises(TrackerIdentityConflict):
            register_post_entry_lifecycle(lifecycle(direction="SHORT"), repo)

    def test_same_symbol_new_lifecycle_is_independent(self):
        repo = PostEntryTrackerRepository()
        register_post_entry_lifecycle(lifecycle(lifecycle_id="TEST-A"), repo)
        register_post_entry_lifecycle(lifecycle(
            lifecycle_id="TEST-B", entry_time=ENTRY + 90 * 60_000, entry_price=110
        ), repo)
        self.assertEqual(len(repo), 2)
        self.assertNotEqual(repo.get("TEST-A").entry_time_ms, repo.get("TEST-B").entry_time_ms)

    def test_disabled_config_skips_registration(self):
        config = PostEntryConfig(enabled=False)
        repo = PostEntryTrackerRepository(config)
        result = register_post_entry_lifecycle(lifecycle(), repo, config)
        self.assertEqual(result.status, REGISTRATION_SKIPPED_DISABLED)
        self.assertEqual(len(repo), 0)


class AckTest(unittest.TestCase):
    def setUp(self):
        self.repo = PostEntryTrackerRepository()
        register_post_entry_lifecycle(lifecycle(), self.repo)
        self.tracker = self.repo.get("TESTUSDT-1785947400000")

    def test_valid_ack_and_duplicate_ack(self):
        self.assertEqual(self.repo.acknowledge_snapshot(self.tracker.lifecycle_id, ENTRY), ACK_COMPLETED)
        self.assertEqual(self.repo.acknowledge_snapshot(self.tracker.lifecycle_id, ENTRY), ACK_ALREADY_COMPLETED)
        self.assertEqual(len(self.tracker.completed_snapshot_times_ms), 1)

    def test_unplanned_ack_rejected(self):
        with self.assertRaises(InvalidSnapshotAcknowledgement):
            self.repo.acknowledge_snapshot(self.tracker.lifecycle_id, ENTRY + 17 * 60_000)

    def test_unknown_lifecycle_ack_rejected(self):
        with self.assertRaises(InvalidSnapshotAcknowledgement):
            self.repo.acknowledge_snapshot("UNKNOWN", ENTRY)

    def test_wrong_path_snapshot_id_rejected(self):
        with self.assertRaises(InvalidSnapshotAcknowledgement):
            self.repo.acknowledge_snapshot(
                self.tracker.lifecycle_id, ENTRY,
                path_snapshot_id="OTHER:1785947400000",
            )

    def test_all_17_ack_complete_tracker(self):
        for time_ms in self.tracker.plan.planned_snapshot_times_ms:
            self.repo.acknowledge_snapshot(self.tracker.lifecycle_id, time_ms)
        self.assertEqual(self.tracker.status, TRACKER_COMPLETED)
        self.assertEqual(len(self.tracker.completed_snapshot_times_ms), 17)
        self.assertEqual(self.tracker.pending_snapshot_times_ms, ())
        self.assertIsNone(self.tracker.next_pending_snapshot_time_ms)

    def test_ack_one_lifecycle_does_not_change_overlapping_lifecycle(self):
        register_post_entry_lifecycle(lifecycle(
            lifecycle_id="TEST-B", entry_time=ENTRY + 90 * 60_000, entry_price=110
        ), self.repo)
        other = self.repo.get("TEST-B")
        before = other.to_dict()
        self.repo.acknowledge_snapshot(self.tracker.lifecycle_id, ENTRY)
        self.assertEqual(other.to_dict(), before)

    def test_mark_incomplete_stops_pending_schedule(self):
        self.repo.mark_tracker_incomplete(self.tracker.lifecycle_id, "DATA_GAP")
        self.assertEqual(self.tracker.status, TRACKER_INCOMPLETE)
        self.assertEqual(self.tracker.pending_snapshot_times_ms, ())


    def test_direct_reconstruction_rejects_incomplete_with_all_snapshots_completed(self):
        payload = self.tracker.to_dict()
        payload["completedSnapshotTimesMs"] = list(payload["plannedSnapshotTimesMs"])
        payload["pendingSnapshotTimesMs"] = []
        payload["nextPendingSnapshotTimeMs"] = None
        payload["status"] = TRACKER_INCOMPLETE
        payload["incompleteReason"] = "x"
        with self.assertRaisesRegex(ValueError, "INCOMPLETE olamaz"):
            PostEntryTrackerState.from_dict(payload)

    def test_mutable_state_cannot_be_bypassed_through_public_properties(self):
        with self.assertRaises(AttributeError):
            self.tracker.status = TRACKER_COMPLETED
        with self.assertRaises(AttributeError):
            self.tracker.completed_snapshot_times_ms = (ENTRY,)
        completed = self.tracker.completed_snapshot_times_ms
        self.assertIsInstance(completed, tuple)
        self.assertEqual(completed, ())


if __name__ == "__main__":
    unittest.main()
