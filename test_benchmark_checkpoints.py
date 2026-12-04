"""The timing harness must project the inventory at the requested point."""
import json
import tempfile
import unittest
from pathlib import Path

from benchmark_checkpoints import file_hash, one_trial, payload_prefixes
from market_structure_research.journal import TimelineJournal
from market_structure_research.payload_store import ResearchPayloadStore


class CheckpointBenchmarkProjectionTest(unittest.TestCase):
    def test_projection_excludes_future_inventory_and_keeps_unique_bindings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            output = root / "measurements"
            output.mkdir()
            store = ResearchPayloadStore(source, create=True, defer_manifest_materialization=True)
            store.checkpoint_manifest(materialize=False)
            journal = TimelineJournal(source, create=True)
            for index in range(2):
                ref = store.put("marketStructureResearch", {"point": index})
                entry = journal.append({
                    "effectiveTimeUtc": f"2026-08-14T00:{index:02d}:00+00:00",
                    "status": "COMPLETED",
                    "matchedResults": [{"marketStructureResearchRef": ref}],
                }, payload_store=store)
                store.checkpoint_manifest(materialize=False, timeline_entry_sha256=entry["entrySha256"])
            store.materialize_manifest()
            expected_hash = file_hash(store.manifest_path)
            store.put("postEntryMarketStructureData", {"futureStage": 4})
            store.checkpoint_manifest(materialize=False)
            lines = journal.path.read_bytes().splitlines(keepends=True)
            prefixes = payload_prefixes(lines, store.manifest_journal_path.read_bytes(), [2])
            trial = one_trial(
                source, output, lines, prefixes[2], 2, "optimized",
                (ResearchPayloadStore, TimelineJournal), warm=True,
            )
            self.assertEqual(trial["inventoryBlobCount"], 2)
            self.assertEqual(trial["hashes"]["research_payload_store/manifest.json"], expected_hash)
            self.assertEqual(trial["historicalFullBlobChecks"], 0)
            self.assertEqual(store.manifest["uniqueBlobCount"], 3)

    def test_ambiguous_duplicate_bindings_are_rejected(self):
        timeline = [json.dumps({"entrySha256": "same"}).encode() + b"\n"]
        entry = json.dumps({"checkpoint": {"timelineEntrySha256": "same"}}).encode() + b"\n"
        with self.assertRaisesRegex(ValueError, "duplicate"):
            payload_prefixes(timeline, entry + entry, [1])


if __name__ == "__main__":
    unittest.main()
