"""Checkpoint caching must trust verified bytes, never file metadata."""
import hashlib
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import zstandard as zstd

from market_structure_research.journal import (
    TimelineJournal, TimelineJournalContractError, TimelineJournalCorruptionError,
)
from market_structure_research.payload_store import (
    PayloadStoreContractError, PayloadStoreCorruptionError, ResearchPayloadStore,
    _ContentVerificationCache, canonical_json_bytes,
)


def record(index, ref=None, status="COMPLETED"):
    return {
        "effectiveTimeUtc": f"2026-08-14T00:{index:02d}:00+00:00",
        "status": status,
        "matchedResults": [] if ref is None else [{"marketStructureResearchRef": ref}],
        "uncertainSymbols": [],
    }


class _CheckpointFixture:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = ResearchPayloadStore(
            self.root, create=True, defer_manifest_materialization=True,
        )
        self.ref = self.store.put("marketStructureResearch", {"v": list(range(100))})
        self.cache = _ContentVerificationCache()

    def validate(self, ref=None, cache=None):
        return self.store.validate_references(
            {"marketStructureResearchRef": self.ref if ref is None else ref},
            _content_verification_cache=self.cache if cache is None else cache,
        )


class CheckpointContentCacheTest(_CheckpointFixture, unittest.TestCase):
    def test_hits_read_each_occurrence_but_do_not_decode_or_hydrate(self):
        with patch.object(self.store, "_read_blob_bytes", wraps=self.store._read_blob_bytes) as read, \
             patch.object(self.store, "_validate_blob_bytes", wraps=self.store._validate_blob_bytes) as decode:
            self.assertEqual(self.validate(), 1)
            self.assertEqual(self.validate(), 1)
            self.assertEqual(self.store.validate_references({"marketStructureResearchRef": self.ref}), 1)
        self.assertEqual(read.call_count, 3)
        self.assertEqual(decode.call_count, 2)  # Cold cache, then explicit full validation.
        self.assertEqual(self.store._cache_size, 0)
        self.assertEqual(len(self.cache), 1)
        self.assertTrue(all(value is None for value in self.cache._entries.values()))

    def test_warm_cache_detects_missing_truncated_and_same_size_modified_blob(self):
        self.validate()
        blob = self.store._blob_path(self.ref["sha256"])
        original = blob.read_bytes()
        stat = blob.stat()
        for change in ("missing", "truncated", "same-size"):
            with self.subTest(change=change):
                if change == "missing":
                    blob.unlink()
                else:
                    content = original[:-1] if change == "truncated" else original[:-1] + bytes([original[-1] ^ 1])
                    blob.write_bytes(content)
                    os.utime(blob, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                    if change == "same-size":
                        self.assertEqual(blob.stat().st_size, stat.st_size)
                        self.assertEqual(blob.stat().st_mtime_ns, stat.st_mtime_ns)
                with self.assertRaises(PayloadStoreCorruptionError):
                    self.validate()
                self.assertEqual(len(self.cache), 1)
                blob.write_bytes(original)
                self.validate()

    def test_failed_content_is_not_remembered(self):
        blob = self.store._blob_path(self.ref["sha256"])
        content = blob.read_bytes()
        blob.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
        with patch.object(self.store, "_validate_blob_bytes", wraps=self.store._validate_blob_bytes) as decode:
            for _ in range(2):
                with self.assertRaises(PayloadStoreCorruptionError):
                    self.validate()
        self.assertEqual(decode.call_count, 2)
        self.assertEqual(len(self.cache), 0)

    def test_warm_cache_checks_entire_ref_contract(self):
        self.validate()
        for update in (
            {"rawBytes": self.ref["rawBytes"] + 1},
            {"compressedBytes": self.ref["compressedBytes"] + 1},
            {"sha256": "0" * 64}, {"payloadKind": ""},
            {"storageSchemaVersion": "999"}, {"codec": "gzip"}, {"extra": True},
        ):
            with self.subTest(update=update), self.assertRaises((PayloadStoreCorruptionError, PayloadStoreContractError)):
                self.validate({**self.ref, **update})
        self.assertEqual(len(self.cache), 1)

    def test_verified_compressed_bytes_cannot_be_reused_under_wrong_raw_sha(self):
        self.validate()
        ref = {**self.ref, "sha256": "f" * 64}
        wrong_blob = self.store._blob_path(ref["sha256"])
        wrong_blob.parent.mkdir(parents=True, exist_ok=True)
        wrong_blob.write_bytes(self.store._blob_path(self.ref["sha256"]).read_bytes())
        with self.assertRaisesRegex(PayloadStoreCorruptionError, "canonical SHA"):
            self.validate(ref)

    def test_invalid_json_and_noncanonical_json_are_never_remembered(self):
        for raw in (b'{', b'{"v": 1}'):
            with self.subTest(raw=raw):
                content = zstd.ZstdCompressor(write_checksum=True).compress(raw)
                ref = {
                    **self.ref, "sha256": hashlib.sha256(raw).hexdigest(),
                    "rawBytes": len(raw), "compressedBytes": len(content),
                }
                blob = self.store._blob_path(ref["sha256"])
                blob.parent.mkdir(parents=True, exist_ok=True)
                blob.write_bytes(content)
                with self.assertRaisesRegex(PayloadStoreCorruptionError, "JSON"):
                    self.validate(ref)
                self.assertEqual(len(self.cache), 0)

    def test_hits_repair_inventory_and_merge_kinds_before_checkpoint(self):
        other_kind = {**self.ref, "payloadKind": "otherKind"}
        self.validate()
        self.validate(other_kind)
        del self.store._manifest["blobIndex"][self.ref["sha256"]]
        with patch.object(self.store, "_validate_blob_bytes", wraps=self.store._validate_blob_bytes) as decode:
            self.validate()
            self.validate(other_kind)
        self.assertEqual(decode.call_count, 0)
        self.store.checkpoint_manifest(materialize=False)
        reopened = ResearchPayloadStore(self.root)
        self.assertEqual(reopened.manifest, self.store.manifest)
        self.assertEqual(
            reopened.manifest["blobIndex"][self.ref["sha256"]]["payloadKinds"],
            ["marketStructureResearch", "otherKind"],
        )

    def test_hits_still_reject_inconsistent_inventory_sizes(self):
        self.validate()
        item = self.store._manifest["blobIndex"][self.ref["sha256"]]
        for field in ("rawBytes", "compressedBytes"):
            with self.subTest(field=field):
                item[field] += 1
                with self.assertRaises(PayloadStoreCorruptionError):
                    self.validate()
                item[field] -= 1

    def test_lru_eviction_and_disabled_cache_revalidate(self):
        cache = _ContentVerificationCache(max_entries=2)
        refs = [self.ref] + [self.store.put("marketStructureResearch", {"v": i}) for i in (1, 2)]
        with patch.object(self.store, "_validate_blob_bytes", wraps=self.store._validate_blob_bytes) as decode:
            for index in (0, 1, 0, 2, 1):
                self.validate(refs[index], cache)
        self.assertEqual(decode.call_count, 4)
        self.assertEqual(len(cache), 2)
        disabled = _ContentVerificationCache(max_entries=0)
        with patch.object(self.store, "_validate_blob_bytes", wraps=self.store._validate_blob_bytes) as decode:
            self.validate(cache=disabled)
            self.validate(cache=disabled)
        self.assertEqual(decode.call_count, 2)
        self.assertEqual(len(disabled), 0)

    def test_recompressed_valid_content_is_fully_verified_on_fingerprint_change(self):
        raw = canonical_json_bytes({"v": list(range(100))})
        variants = {}
        pair = None
        for level in range(1, 23):
            content = zstd.ZstdCompressor(level=level, write_checksum=True, write_content_size=True).compress(raw)
            previous = variants.get(len(content))
            if previous is not None and previous != content:
                pair = (previous, content)
                break
            variants[len(content)] = content
        self.assertIsNotNone(pair, "Fixture needs two equal-size, distinct valid frames")
        ref = {**self.ref, "compressedBytes": len(pair[0])}
        blob = self.store._blob_path(ref["sha256"])
        del self.store._manifest["blobIndex"][ref["sha256"]]
        blob.write_bytes(pair[0])
        self.validate(ref)
        blob.write_bytes(pair[1])
        with patch.object(self.store, "_validate_blob_bytes", wraps=self.store._validate_blob_bytes) as decode:
            self.validate(ref)
            self.validate(ref)
        self.assertEqual(decode.call_count, 1)
        self.assertEqual(len(self.cache), 2)
        self.assertEqual(self.store.resolve(ref), {"v": list(range(100))})

    def test_reference_schema_checked_at_every_nested_occurrence(self):
        self.validate()
        with self.assertRaises(PayloadStoreContractError):
            self.store.validate_references(
                [{"marketStructureResearchRef": self.ref}, {"marketStructureResearchRef": {**self.ref, "rawBytes": True}}],
                _content_verification_cache=self.cache,
            )

    def test_cache_modes_cannot_be_combined(self):
        with self.assertRaises(ValueError):
            self.store.validate_references({}, _integrity_cache=set(), _content_verification_cache=self.cache)

    def test_shared_cache_is_safe_for_parallel_checks(self):
        with ThreadPoolExecutor(max_workers=8) as executor:
            self.assertEqual(list(executor.map(lambda _: self.validate(), range(40))), [1] * 40)
        self.assertEqual(len(self.cache), 1)
        self.assertEqual(self.store._cache_size, 0)


class TimelineCheckpointCacheTest(_CheckpointFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.journal = TimelineJournal(self.root, create=True)
        self.journal.append(record(0, self.ref), payload_store=self.store)

    def test_append_uses_cache_but_public_replay_and_reopen_are_cold(self):
        with patch.object(self.store, "_validate_blob_bytes", wraps=self.store._validate_blob_bytes) as decode:
            self.journal.append(record(1), payload_store=self.store)
            self.assertEqual(decode.call_count, 0)
            self.journal.replay(recover_tail=False, payload_store=self.store)
            self.assertEqual(decode.call_count, 1)
            reopened = TimelineJournal(self.root)
            reopened.append(record(2), payload_store=self.store)
            self.assertEqual(decode.call_count, 2)

    def test_missing_old_blob_blocks_new_point_without_journal_append(self):
        prefix = self.journal.path.read_bytes()
        self.store._blob_path(self.ref["sha256"]).unlink()
        with self.assertRaises(PayloadStoreCorruptionError):
            self.journal.append(record(1), payload_store=self.store)
        self.assertEqual(self.journal.path.read_bytes(), prefix)

    def test_same_size_old_blob_corruption_blocks_append_even_with_restored_mtime(self):
        prefix = self.journal.path.read_bytes()
        blob = self.store._blob_path(self.ref["sha256"])
        original = blob.read_bytes()
        stat = blob.stat()
        blob.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        os.utime(blob, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        with self.assertRaises(PayloadStoreCorruptionError):
            self.journal.append(record(1), payload_store=self.store)
        self.assertEqual(self.journal.path.read_bytes(), prefix)

    def test_independent_writer_is_replayed_and_its_refs_are_merged(self):
        self.store.checkpoint_manifest(materialize=False)
        other_store = ResearchPayloadStore(self.root, defer_manifest_materialization=True)
        other_ref = other_store.put("marketStructureResearch", {"other": [1, 2, 3]})
        TimelineJournal(self.root).append(record(1, other_ref), payload_store=other_store)
        other_store.checkpoint_manifest(materialize=False)
        with patch.object(self.store, "_validate_blob_bytes", wraps=self.store._validate_blob_bytes) as decode:
            entry = self.journal.append(record(2), payload_store=self.store)
        self.assertEqual(decode.call_count, 1)
        self.assertEqual(entry["sequence"], 3)
        self.store.checkpoint_manifest(materialize=False)
        self.assertEqual(self.store.manifest, ResearchPayloadStore(self.root).manifest)
        self.assertEqual(self.store.manifest["uniqueBlobCount"], 2)

    def test_warm_cache_keeps_hash_chain_checks_and_partial_tail_recovery(self):
        prefix = self.journal.path.read_bytes()
        with self.journal.path.open("ab") as handle:
            handle.write(b'{"incomplete":')
        self.journal.append(record(1), payload_store=self.store)
        self.assertEqual(next(self.journal.recovery_root.glob("timeline_journal_tail_*.bin")).read_bytes(), b'{"incomplete":')
        content = self.journal.path.read_bytes()
        self.journal.path.write_bytes(content.replace(b'"sequence":1', b'"sequence":9', 1))
        with self.assertRaises(TimelineJournalCorruptionError):
            self.journal.append(record(2), payload_store=self.store)
        self.assertEqual(content[:len(prefix)], prefix)

    def test_fsync_failure_and_resume_keep_durable_sequence_authoritative(self):
        with patch("market_structure_research.journal.os.fsync", side_effect=OSError("fsync failed")):
            with self.assertRaisesRegex(OSError, "fsync failed"):
                self.journal.append(record(1), payload_store=self.store)
        # The complete write may survive a failed fsync; replay, not the cache,
        # determines whether this point exists after reopening.
        reopened = TimelineJournal(self.root)
        self.assertEqual(len(reopened.replay(payload_store=self.store).envelopes), 2)
        with self.assertRaises(TimelineJournalContractError):
            reopened.append(record(1), payload_store=self.store)
        self.assertEqual(reopened.append(record(2), payload_store=self.store)["sequence"], 3)

    def test_public_replay_is_mutation_isolated(self):
        first = self.journal.replay(payload_store=self.store)
        first.timeline[0]["matchedResults"].clear()
        first.envelopes[0]["sequence"] = 900
        first.retry_attempt_history.clear()
        second = self.journal.replay(payload_store=self.store)
        self.assertEqual(second.envelopes[0]["sequence"], 1)
        self.assertEqual(second.timeline[0]["matchedResults"], record(0, self.ref)["matchedResults"])


if __name__ == "__main__":
    unittest.main()
