import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from market_structure_research.journal import (
    TimelineJournal,
    TimelineJournalContractError,
    TimelineJournalCorruptionError,
)
from market_structure_research.lifecycle_storage import (
    LifecycleStorageContractError,
    materialize_lifecycle_record,
    normalize_lifecycle_record,
)
from market_structure_research.payload_store import (
    ResearchPayloadStore,
    canonical_json_bytes,
)


def _record(time_value, status="COMPLETED", payload=None):
    return {
        "effectiveTimeUtc": time_value,
        "status": status,
        "matchedResults": [] if payload is None else [payload],
        "uncertainSymbols": [],
    }


class TimelineJournalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = ResearchPayloadStore(
            self.root, create=True, defer_manifest_materialization=True
        )
        self.store.checkpoint_manifest(materialize=False)
        self.journal = TimelineJournal(self.root, create=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_prefix_is_immutable_and_record_is_scanner_only(self):
        first = self.journal.append(
            _record("2026-01-01T00:00:00+00:00"), payload_store=self.store
        )
        prefix = self.journal.path.read_bytes()
        second = self.journal.append(
            _record("2026-01-01T00:15:00+00:00"), payload_store=self.store
        )
        combined = self.journal.path.read_bytes()
        self.assertEqual(combined[: len(prefix)], prefix)
        self.assertEqual(first["sequence"], 1)
        self.assertEqual(second["sequence"], 2)
        self.assertEqual(second["previousEntrySha256"], first["entrySha256"])
        with self.assertRaisesRegex(TimelineJournalContractError, "türetilmiş"):
            self.journal.append({
                **_record("2026-01-01T00:30:00+00:00"),
                "lifecycleResults": [],
            })

    def test_failed_retry_and_completed_duplicate_contract(self):
        time_value = "2026-01-01T00:00:00+00:00"
        failed = self.journal.append(_record(time_value, "FAILED"))
        completed = self.journal.append(_record(time_value, "COMPLETED"))
        self.assertEqual(failed["attempt"], 1)
        self.assertEqual(completed["attempt"], 2)
        replay = self.journal.replay()
        self.assertEqual(replay.timeline[0]["status"], "COMPLETED")
        self.assertEqual(len(replay.retry_attempt_history[time_value]), 2)
        with self.assertRaisesRegex(TimelineJournalContractError, "supersede"):
            self.journal.append(_record(time_value, "FAILED"))

    def test_internal_corruption_and_sequence_gap_fail_closed(self):
        self.journal.append(_record("2026-01-01T00:00:00+00:00"))
        self.journal.append(_record("2026-01-01T00:15:00+00:00"))
        rows = [json.loads(line) for line in self.journal.path.read_text().splitlines()]
        rows[0]["sequence"] = 7
        self.journal.path.write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
        with self.assertRaises(TimelineJournalCorruptionError):
            self.journal.replay(recover_tail=False)

    def test_only_incomplete_last_line_is_quarantined(self):
        self.journal.append(_record("2026-01-01T00:00:00+00:00"))
        prefix = self.journal.path.read_bytes()
        with self.journal.path.open("ab") as handle:
            handle.write(b'{"journalSchemaVersion":"2.0"')
        replay = self.journal.replay(recover_tail=True)
        self.assertEqual(self.journal.path.read_bytes(), prefix)
        self.assertIsNotNone(replay.recovered_tail_path)
        self.assertTrue(replay.recovered_tail_path.exists())

    def test_metrics_is_separate_and_linked_by_entry_sha(self):
        entry = self.journal.append(_record("2026-01-01T00:00:00+00:00"))
        before = self.journal.path.read_bytes()
        self.journal.append_metrics({
            "timelineEntrySha256": entry["entrySha256"],
            "metricsStatus": "COMPLETE",
            "checkpointDurationSeconds": 0.1,
        })
        self.assertEqual(self.journal.path.read_bytes(), before)
        metric = json.loads(self.journal.metrics_path.read_text())
        self.assertEqual(metric["timelineEntrySha256"], entry["entrySha256"])

    def test_missing_metrics_materializes_partial_without_rerun(self):
        entry = self.journal.append(_record("2026-01-01T00:00:00+00:00"))
        materialized = self.journal.materialize_timeline()
        self.assertEqual(len(materialized), 1)
        self.assertEqual(materialized[0]["checkpointMetricsStatus"], "PARTIAL_METRICS")
        self.assertEqual(self.journal.replay().envelopes[0]["entrySha256"], entry["entrySha256"])

    def test_missing_referenced_blob_fails_replay_closed(self):
        heavy = {"status": "OK", "values": list(range(4000))}
        self.journal.append(
            _record(
                "2026-01-01T00:00:00+00:00",
                payload={"marketStructureResearch": heavy},
            ),
            payload_store=self.store,
        )
        blob = next(self.store.blobs_root.rglob("*.zst"))
        blob.unlink()
        with self.assertRaisesRegex(Exception, "Blob|blob"):
            self.journal.replay(recover_tail=False, payload_store=self.store)

    def test_25_and_385_point_journal_growth_is_linear(self):
        sizes = {}
        for point_count in (25, 385):
            with tempfile.TemporaryDirectory() as directory:
                journal = TimelineJournal(directory, create=True)
                prefixes = []
                for index in range(point_count):
                    before = journal.path.read_bytes()
                    journal.append(_record(f"2026-01-{index + 1:03d}T00:00:00+00:00"))
                    after = journal.path.read_bytes()
                    self.assertEqual(after[: len(before)], before)
                    prefixes.append(len(after) - len(before))
                sizes[point_count] = journal.path.stat().st_size
                self.assertEqual(
                    len(journal.path.read_text().splitlines()), point_count
                )
                self.assertLessEqual(sizes[point_count], point_count * max(prefixes))
        self.assertLess(sizes[385], sizes[25] * 16)


class ManifestJournalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_phase1_manifest_only_store_has_no_migration_fallback(self):
        store_root = self.root / "research_payload_store"
        store_root.mkdir(parents=True)
        (store_root / "manifest.json").write_text(
            json.dumps({"storageSchemaVersion": "1.0"})
        )
        with self.assertRaisesRegex(Exception, "Faz 1|journal"):
            ResearchPayloadStore(self.root, create=False)
        with self.assertRaisesRegex(Exception, "Faz 1|journal"):
            TimelineJournal(self.root, create=False)

    def test_independent_stores_append_merge_without_lost_update(self):
        first = ResearchPayloadStore(
            self.root, create=True, defer_manifest_materialization=True
        )
        first.put("A", {"value": "a"})
        first.checkpoint_manifest(materialize=False)
        prefix = first.manifest_journal_path.read_bytes()

        second = ResearchPayloadStore(
            self.root, create=False, defer_manifest_materialization=True
        )
        second.put("B", {"value": "b"})
        second.checkpoint_manifest(materialize=False)
        self.assertEqual(
            second.manifest_journal_path.read_bytes()[: len(prefix)], prefix
        )

        first.put("C", {"value": "c"})
        first.checkpoint_manifest(materialize=False)
        reopened = ResearchPayloadStore(self.root, create=False)
        self.assertEqual(reopened.manifest["uniqueBlobCount"], 3)
        self.assertFalse(first.manifest_path.exists())
        final = reopened.materialize_manifest(observed_point_count=2)
        self.assertEqual(final["uniqueBlobCount"], 3)
        self.assertTrue(reopened.manifest_path.exists())

    def test_checkpoint_projects_durable_append_with_one_full_replay(self):
        first = ResearchPayloadStore(
            self.root, create=True, defer_manifest_materialization=True
        )
        payload = {"value": "shared"}
        first.put("A", payload)
        first.checkpoint_manifest(materialize=False)
        second = ResearchPayloadStore(self.root, create=False)
        second.put("B", payload)
        second.put("C", {"value": "other writer"})
        second.checkpoint_manifest(materialize=False)
        first.put("D", payload)
        first.put("D", payload)
        with patch.object(
            first, "_replay_manifest_journal_locked",
            wraps=first._replay_manifest_journal_locked,
        ) as replay:
            first.checkpoint_manifest(materialize=False)
        self.assertEqual(replay.call_count, 1)
        reopened = ResearchPayloadStore(self.root, create=False)
        self.assertEqual(first.manifest, reopened.manifest)
        self.assertEqual(first.manifest["uniqueBlobCount"], 2)
        self.assertEqual(first.manifest["dedupHitCount"], 3)
        first.checkpoint_manifest(materialize=False)
        self.assertEqual(first.manifest["dedupHitCount"], 3)
        self.assertEqual(first.materialize_manifest(), reopened.materialize_manifest())

    def test_checkpoint_merge_preserves_public_snapshot_isolation(self):
        first = ResearchPayloadStore(self.root, create=True)
        first.put("A", {"value": "initial"})
        first.checkpoint_manifest()
        snapshot = first.manifest
        first.put("B", {"value": "pending"})
        second = ResearchPayloadStore(self.root, create=False)
        second.put("C", {"value": "another writer"})
        second.checkpoint_manifest()
        first.checkpoint_manifest()
        self.assertEqual(first.manifest["uniqueBlobCount"], 3)
        self.assertEqual(snapshot["uniqueBlobCount"], 1)
        self.assertEqual(len(snapshot["blobIndex"]), 1)
        snapshot["blobIndex"].clear()
        self.assertEqual(first.manifest["uniqueBlobCount"], 3)
        self.assertEqual(first.manifest, ResearchPayloadStore(self.root).manifest)

    def test_exactly_one_manifest_checkpoint_can_bind_each_timeline_entry(self):
        timeline = TimelineJournal(self.root, create=True)
        store = ResearchPayloadStore(
            self.root, create=True, defer_manifest_materialization=True
        )
        initial = store.checkpoint_manifest(materialize=False)
        self.assertIsNone(initial["checkpoint"])
        seen = []
        for index in range(25):
            entry = timeline.append(
                _record(f"2026-02-{index + 1:02d}T00:00:00+00:00")
            )
            store.put("pointPayload", {"point": index})
            delta = store.checkpoint_manifest(
                materialize=False,
                timeline_entry_sha256=entry["entrySha256"],
            )
            seen.append(delta["checkpoint"]["timelineEntrySha256"])
        self.assertEqual(len(seen), 25)
        self.assertEqual(len(set(seen)), 25)
        rows = [
            json.loads(line)
            for line in store.manifest_journal_path.read_text().splitlines()
        ]
        point_rows = [row for row in rows if row["checkpoint"] is not None]
        self.assertEqual(len(point_rows), 25)
        self.assertEqual(
            [row["checkpoint"]["timelineEntrySha256"] for row in point_rows],
            seen,
        )

    def test_incomplete_manifest_tail_is_quarantined_and_prefix_replayed(self):
        store = ResearchPayloadStore(
            self.root, create=True, defer_manifest_materialization=True
        )
        store.put("A", {"value": 1})
        store.checkpoint_manifest(materialize=False)
        prefix = store.manifest_journal_path.read_bytes()
        with store.manifest_journal_path.open("ab") as handle:
            handle.write(b'{"manifestJournalSchemaVersion":"2.0"')
        reopened = ResearchPayloadStore(
            self.root, create=False, defer_manifest_materialization=True
        )
        self.assertEqual(reopened.manifest_journal_path.read_bytes(), prefix)
        recovered = list((self.root / ".recovery").glob("manifest_journal_tail_*.bin"))
        self.assertEqual(len(recovered), 1)
        self.assertEqual(reopened.manifest["uniqueBlobCount"], 1)

    def test_internal_manifest_journal_corruption_fails_closed(self):
        store = ResearchPayloadStore(
            self.root, create=True, defer_manifest_materialization=True
        )
        store.checkpoint_manifest(materialize=False)
        store.put("A", {"value": 1})
        store.checkpoint_manifest(materialize=False)
        rows = store.manifest_journal_path.read_text().splitlines()
        first = json.loads(rows[0])
        first["sequence"] = 9
        rows[0] = json.dumps(first)
        store.manifest_journal_path.write_text("\n".join(rows) + "\n")
        with self.assertRaisesRegex(Exception, "sequence|Sequence"):
            ResearchPayloadStore(
                self.root, create=False, defer_manifest_materialization=True
            )


class LifecycleNormalizationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = ResearchPayloadStore(self.root, create=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_core_dedup_payload_refs_overlay_and_full_projection(self):
        heavy = {"status": "OK", "values": list(range(2000))}
        compact = self.store.compact_copy({
            "symbol": "BTCUSDT",
            "atr14_1h": 4.0,
            "marketStructureResearch": heavy,
            "preEntryContext": {"preEntryContextVersion": "1.1"},
            "preEntryContextVersion": "1.1",
        })
        logical = {
            "signalId": "A",
            "initialSnapshot": compact,
        }
        first = normalize_lifecycle_record(logical, self.store)
        second = normalize_lifecycle_record(
            {**logical, "signalId": "B"}, self.store
        )
        self.assertNotIn("initialSnapshot", first)
        self.assertEqual(
            first["initialSnapshotCoreRef"]["sha256"],
            second["initialSnapshotCoreRef"]["sha256"],
        )
        self.assertIn(
            "marketStructureResearchRef", first["initialSnapshotPayloadRefs"]
        )
        self.assertIn("preEntryContext", first["initialSnapshotOverlay"])
        restored = materialize_lifecycle_record(first, self.store, mode="FULL")
        expected = self.store.hydrate_copy(compact)
        self.assertEqual(restored["initialSnapshot"], expected)

    def test_inline_and_normalized_mix_rejected(self):
        normalized = normalize_lifecycle_record(
            {"signalId": "A", "initialSnapshot": {"x": 1}}, self.store
        )
        normalized["initialSnapshot"] = {"x": 1}
        with self.assertRaisesRegex(LifecycleStorageContractError, "inline"):
            normalize_lifecycle_record(normalized, self.store)

    def test_overlay_collision_fails_closed(self):
        normalized = normalize_lifecycle_record(
            {"signalId": "A", "initialSnapshot": {"x": 1}}, self.store
        )
        normalized["initialSnapshotOverlay"]["preEntryContextVersion"] = "1.1"
        core = self.store.resolve(normalized["initialSnapshotCoreRef"])
        core["preEntryContextVersion"] = "bad"
        normalized["initialSnapshotCoreRef"] = self.store.put(
            "lifecycleInitialSnapshotCore", core
        )
        with self.assertRaisesRegex(LifecycleStorageContractError, "çakışması"):
            materialize_lifecycle_record(normalized, self.store)

    def test_pre_entry_overlay_enrichment_never_resolves_core_or_heavy_refs(self):
        from market_breadth import enrich_lifecycle_pre_entry_context

        heavy_ref = self.store.put("marketStructureResearch", {"x": list(range(50))})
        normalized = normalize_lifecycle_record({
            "signalId": "A",
            "initialSnapshot": {
                "priceChange1hPct": 5.0,
                "relativeVolume15m": 2.0,
                "openInterestChange1hPct": 1.0,
                "normalizedMove1h": 1.5,
                "atr14_1h": 2.0,
                "breakoutObservationWindow": [],
                "marketStructureResearchRef": heavy_ref,
                "coreOnly": "must-not-resolve",
            },
        }, self.store)
        refs_before = copy.deepcopy(normalized["initialSnapshotPayloadRefs"])
        candidates = [{
            "variantLifecycleId": "A",
            "preEntryContext": {
                "preEntryContextVersion": "1.1",
                "featureCutoffTimeMs": 1,
            },
        }]
        with patch.object(
            self.store, "resolve", side_effect=AssertionError("resolver called")
        ):
            enriched, count = enrich_lifecycle_pre_entry_context(
                {"signals": [normalized]}, candidates, payload_store=self.store
            )
        self.assertEqual(count, 1)
        signal = enriched["signals"][0]
        self.assertEqual(signal["initialSnapshotPayloadRefs"], refs_before)
        self.assertEqual(
            signal["initialSnapshotOverlay"]["preEntryContextVersion"], "1.1"
        )

    def test_pre_entry_market_panel_is_chunked_per_time_and_stream_hydrated(self):
        from market_breadth import _write_market_panel_refs, iter_market_panel_rows

        path = self.root / "market_panel.jsonl"
        rows = [
            {
                "effectiveTimeMs": time_ms,
                "effectiveTimeUtc": f"T{time_ms}",
                "symbol": symbol,
                "value": index,
            }
            for index, (time_ms, symbol) in enumerate(
                ((1, "B"), (1, "A"), (2, "B"), (2, "A"))
            )
        ]
        _write_market_panel_refs(path, rows, self.store)
        physical = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual(len(physical), 2)
        self.assertTrue(all("marketPanelChunkRef" in row for row in physical))
        self.assertFalse(any("symbol" in row for row in physical))
        restored = list(iter_market_panel_rows(path, self.store))
        self.assertEqual(
            restored,
            sorted(rows, key=lambda row: (row["effectiveTimeMs"], row["symbol"])),
        )


if __name__ == "__main__":
    unittest.main()
