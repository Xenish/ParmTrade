import tempfile
import unittest
from pathlib import Path

from post_entry_research.artifact_conflicts import (
    assert_no_numbered_conflict_copies,
    find_numbered_conflict_copies,
)


class ArtifactConflictCopyTest(unittest.TestCase):
    def test_critical_numbered_copy_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "timeline.jsonl").write_text("", encoding="utf-8")
            conflict = root / "timeline 2.jsonl"
            conflict.write_text("", encoding="utf-8")
            self.assertEqual(find_numbered_conflict_copies(root), (conflict,))
            with self.assertRaisesRegex(RuntimeError, "timeline 2.jsonl"):
                assert_no_numbered_conflict_copies(root)

    def test_unrelated_numbered_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes 2.json").write_text("{}", encoding="utf-8")
            self.assertEqual(find_numbered_conflict_copies(root), ())
            assert_no_numbered_conflict_copies(root)

    def test_resume_metadata_progress_and_quota_conflicts_are_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            names = (
                "run_metadata 2.json", "progress 3.json",
                "post_entry_api_quota_summary 4.json",
            )
            for name in names:
                (root / name).write_text("{}", encoding="utf-8")
            self.assertEqual(
                {path.name for path in find_numbered_conflict_copies(root)},
                set(names),
            )


if __name__ == "__main__":
    unittest.main()
