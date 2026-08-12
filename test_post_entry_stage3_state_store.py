import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from post_entry_research.config import PostEntryConfig
from post_entry_research.registration import register_post_entry_lifecycle
from post_entry_research.state_store import (
    PostEntryStateConfigMismatch, PostEntryStateCorruptionError,
    PostEntryStateVersionMismatch, PostEntryTrackerStateStore,
    serialize_tracker_state,
)
from post_entry_research.tracker import PostEntryTrackerRepository
from test_post_entry_stage3_tracker import ENTRY, lifecycle


class StateStoreTest(unittest.TestCase):
    def make_repo(self, config=PostEntryConfig()):
        repo = PostEntryTrackerRepository(config)
        register_post_entry_lifecycle(lifecycle(), repo, config)
        return repo

    def test_save_load_round_trip_exact(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "post_entry_tracker_state.json"
            repo = self.make_repo(); repo.acknowledge_snapshot(repo.all()[0].lifecycle_id, ENTRY)
            store = PostEntryTrackerStateStore(path)
            store.save(repo)
            loaded = store.load()
            self.assertEqual(serialize_tracker_state(loaded), serialize_tracker_state(repo))

    def test_serialization_is_deterministic(self):
        repo = self.make_repo()
        self.assertEqual(len({serialize_tracker_state(repo) for _ in range(100)}), 1)

    def test_corrupt_json_is_rejected(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"; path.write_text("{bad", encoding="utf-8")
            with self.assertRaises(PostEntryStateCorruptionError):
                PostEntryTrackerStateStore(path).load()

    def test_config_hash_mismatch_is_rejected(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            PostEntryTrackerStateStore(path).save(self.make_repo())
            with self.assertRaises(PostEntryStateConfigMismatch):
                PostEntryTrackerStateStore(path, PostEntryConfig(interval_minutes=30)).load()

    def test_schema_and_engine_mismatch_are_rejected(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            store = PostEntryTrackerStateStore(path); store.save(self.make_repo())
            payload = json.loads(path.read_text())
            payload["schemaVersion"] = "999"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(PostEntryStateVersionMismatch): store.load()

    def test_atomic_replace_failure_preserves_old_state(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            repo = self.make_repo(); store = PostEntryTrackerStateStore(path); store.save(repo)
            old = path.read_bytes()
            repo.acknowledge_snapshot(repo.all()[0].lifecycle_id, ENTRY)
            with patch("post_entry_research.state_store.os.replace", side_effect=OSError("boom")):
                with self.assertRaises(OSError): store.save(repo)
            self.assertEqual(path.read_bytes(), old)
            self.assertFalse(path.with_name(path.name + ".tmp").exists())

    def test_disabled_store_does_not_write_file(self):
        with TemporaryDirectory() as temporary:
            config = PostEntryConfig(enabled=False)
            path = Path(temporary) / "state.json"
            repo = PostEntryTrackerRepository(config)
            self.assertFalse(PostEntryTrackerStateStore(path, config).save(repo))
            self.assertFalse(path.exists())


    def test_incomplete_with_all_snapshots_completed_is_corruption(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            store = PostEntryTrackerStateStore(path)
            store.save(self.make_repo())
            payload = json.loads(path.read_text(encoding="utf-8"))
            tracker = next(iter(payload["trackers"].values()))
            tracker["completedSnapshotTimesMs"] = list(tracker["plannedSnapshotTimesMs"])
            tracker["pendingSnapshotTimesMs"] = []
            tracker["nextPendingSnapshotTimeMs"] = None
            tracker["status"] = "INCOMPLETE"
            tracker["incompleteReason"] = "x"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(PostEntryStateCorruptionError):
                store.load()

    def test_state_rejects_unknown_feature_field(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"; store = PostEntryTrackerStateStore(path)
            store.save(self.make_repo())
            payload = json.loads(path.read_text())
            tracker = next(iter(payload["trackers"].values()))
            tracker["runningMFE"] = 5
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(PostEntryStateCorruptionError): store.load()


if __name__ == "__main__":
    unittest.main()
