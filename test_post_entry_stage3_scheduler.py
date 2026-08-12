import unittest

from post_entry_research.registration import register_post_entry_lifecycle
from post_entry_research.scheduler import (
    get_due_snapshot_obligations, group_due_obligations_by_symbol_and_time,
    get_tracking_summary, required_tail_replay_end_ms,
)
from post_entry_research.tracker import PostEntryTrackerRepository
from test_post_entry_stage3_tracker import ENTRY, lifecycle


class SchedulerTest(unittest.TestCase):
    def repo(self):
        repo = PostEntryTrackerRepository()
        register_post_entry_lifecycle(lifecycle(), repo)
        return repo

    def test_t0_exactly_due(self):
        due = get_due_snapshot_obligations(self.repo(), ENTRY)
        self.assertEqual([item.analysis_time_ms for item in due], [ENTRY])

    def test_t_plus_14_only_t0_due(self):
        due = get_due_snapshot_obligations(self.repo(), ENTRY + 14 * 60_000)
        self.assertEqual([item.minutes_since_entry for item in due], [0])

    def test_t_plus_15_returns_t0_and_t15_when_unacked(self):
        due = get_due_snapshot_obligations(self.repo(), ENTRY + 15 * 60_000)
        self.assertEqual([item.minutes_since_entry for item in due], [0, 15])

    def test_resume_t45_without_ack_returns_all_missed(self):
        due = get_due_snapshot_obligations(self.repo(), ENTRY + 45 * 60_000)
        self.assertEqual([item.minutes_since_entry for item in due], [0, 15, 30, 45])

    def test_resume_t45_after_t0_t15_ack(self):
        repo = self.repo()
        tracker = repo.all()[0]
        repo.acknowledge_snapshot(tracker.lifecycle_id, ENTRY)
        repo.acknowledge_snapshot(tracker.lifecycle_id, ENTRY + 15 * 60_000)
        due = get_due_snapshot_obligations(repo, ENTRY + 45 * 60_000)
        self.assertEqual([item.minutes_since_entry for item in due], [30, 45])

    def test_due_order_is_analysis_time_symbol_lifecycle(self):
        repo = PostEntryTrackerRepository()
        register_post_entry_lifecycle(lifecycle(lifecycle_id="B", symbol="BTCUSDT"), repo)
        register_post_entry_lifecycle(lifecycle(lifecycle_id="A", symbol="BTCUSDT"), repo)
        register_post_entry_lifecycle(lifecycle(lifecycle_id="C", symbol="ETHUSDT"), repo)
        due = get_due_snapshot_obligations(repo, ENTRY)
        self.assertEqual([(x.analysis_time_ms, x.symbol, x.lifecycle_id) for x in due], [
            (ENTRY, "BTCUSDT", "A"), (ENTRY, "BTCUSDT", "B"), (ENTRY, "ETHUSDT", "C"),
        ])

    def test_completed_tracker_returns_no_due(self):
        repo = self.repo(); tracker = repo.all()[0]
        for time_ms in tracker.plan.planned_snapshot_times_ms:
            repo.acknowledge_snapshot(tracker.lifecycle_id, time_ms)
        self.assertEqual(get_due_snapshot_obligations(repo, ENTRY + 300 * 60_000), ())

    def test_overlapping_same_symbol_lifecycles_both_due(self):
        repo = PostEntryTrackerRepository()
        register_post_entry_lifecycle(lifecycle(lifecycle_id="A"), repo)
        register_post_entry_lifecycle(lifecycle(
            lifecycle_id="B", entry_time=ENTRY + 90 * 60_000, entry_price=110
        ), repo)
        due = get_due_snapshot_obligations(repo, ENTRY + 90 * 60_000)
        at_90 = [item for item in due if item.analysis_time_ms == ENTRY + 90 * 60_000]
        self.assertEqual([item.lifecycle_id for item in at_90], ["A", "B"])

    def test_grouping_by_symbol_and_time_reuses_market_key(self):
        repo = PostEntryTrackerRepository()
        register_post_entry_lifecycle(lifecycle(lifecycle_id="A", symbol="BTCUSDT"), repo)
        register_post_entry_lifecycle(lifecycle(lifecycle_id="B", symbol="BTCUSDT"), repo)
        register_post_entry_lifecycle(lifecycle(lifecycle_id="C", symbol="ETHUSDT"), repo)
        groups = group_due_obligations_by_symbol_and_time(get_due_snapshot_obligations(repo, ENTRY))
        self.assertEqual([(symbol, time, len(items)) for symbol, time, items in groups], [
            ("BTCUSDT", ENTRY, 2), ("ETHUSDT", ENTRY, 1),
        ])

    def test_tail_end_uses_max_active_end(self):
        repo = PostEntryTrackerRepository()
        register_post_entry_lifecycle(lifecycle(lifecycle_id="A"), repo)
        register_post_entry_lifecycle(lifecycle(
            lifecycle_id="B", entry_time=ENTRY + 90 * 60_000, entry_price=110
        ), repo)
        scan_end = ENTRY + 60 * 60_000
        self.assertEqual(required_tail_replay_end_ms(repo, scan_end), ENTRY + 330 * 60_000)

    def test_completed_and_incomplete_trackers_are_ignored_by_tail(self):
        repo = self.repo(); tracker = repo.all()[0]
        for time_ms in tracker.plan.planned_snapshot_times_ms:
            repo.acknowledge_snapshot(tracker.lifecycle_id, time_ms)
        self.assertIsNone(required_tail_replay_end_ms(repo, ENTRY))
        repo2 = self.repo(); repo2.mark_tracker_incomplete(repo2.all()[0].lifecycle_id, "ABORT")
        self.assertIsNone(required_tail_replay_end_ms(repo2, ENTRY))

    def test_tracking_summary_is_non_decision_metadata(self):
        repo = self.repo()
        summary = get_tracking_summary(repo, as_of_time_ms=ENTRY + 30 * 60_000, scan_end_ms=ENTRY)
        self.assertEqual(summary["active"], 1)
        self.assertEqual(summary["dueObligationCount"], 3)
        self.assertTrue(summary["tailReplayRequired"])


if __name__ == "__main__":
    unittest.main()
