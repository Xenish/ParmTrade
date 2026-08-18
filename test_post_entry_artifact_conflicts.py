import tempfile
import unittest
from pathlib import Path

from post_entry_research.artifact_conflicts import (
    _numbered_patterns,
    assert_no_artifact_representation_conflicts,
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


    def test_numbered_pattern_contract_matches_exact_generic_audit_spellings(self):
        patterns = _numbered_patterns("foo.jsonl")
        for filename in ("foo 2.jsonl", "foo 2.jsonl.zst", "foo.jsonl 2.zst"):
            with self.subTest(filename=filename):
                self.assertTrue(any(pattern.fullmatch(filename) for pattern in patterns))

    def test_phase0_numbered_compressed_conflict_name_variants_are_detected(self):
        cases = (
            "foo 2.jsonl",
            "foo 2.jsonl.zst",
            "foo.jsonl 2.zst",
        )
        # Use a canonical Phase-0 artifact basename so the detector's explicit
        # critical-file allowlist applies to each spelling variant.
        mapped = (
            "timeline 2.jsonl",
            "timeline 2.jsonl.zst",
            "timeline.jsonl 2.zst",
        )
        for requested, filename in zip(cases, mapped):
            with self.subTest(requested=requested):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    conflict = root / filename
                    conflict.write_bytes(b"")
                    self.assertIn(conflict, find_numbered_conflict_copies(root))

    def test_phase0_legacy_plus_sealed_representation_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "timeline.jsonl").write_bytes(b'{}\n')
            (root / "timeline.jsonl.zst").write_bytes(b"not-required-for-conflict-scan")
            with self.assertRaisesRegex(RuntimeError, "legacy ve sealed"):
                assert_no_artifact_representation_conflicts(root)


    def test_nested_universal_5m_numbered_conflict_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "universal_5m"
            nested.mkdir()
            conflict = nested / "universal_5m_path 2.jsonl.zst"
            conflict.write_bytes(b"")
            self.assertIn(conflict, find_numbered_conflict_copies(root))
            with self.assertRaisesRegex(RuntimeError, "universal_5m_path 2.jsonl.zst"):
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
