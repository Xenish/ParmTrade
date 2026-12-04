from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from market_structure_research.payload_store import (
    PayloadStoreContractError,
    PayloadStoreCorruptionError,
    ResearchPayloadStore,
    artifact_storage_contract,
    build_storage_acceptance_report,
    canonical_json_bytes,
    read_json,
    read_jsonl,
    validate_artifact_storage_contract,
    validate_run_artifact_references,
    write_json_atomic,
    write_jsonl_atomic,
)
from post_entry_research.artifacts import (
    PostEntryFeatureArtifactStore,
    PostEntryMarketStructureArtifactStore,
)
from post_entry_research.collector import validate_market_structure_raw_record
from post_entry_research.derived import load_and_validate_stage4_inputs


class ResearchPayloadStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name)
        self.store = ResearchPayloadStore(self.run_dir, create=True)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def payload(marker="A"):
        return {
            "marketStructureResearchVersion": "test-v1",
            "status": "COMPLETE",
            "timeframes": {
                "15m": {"zones": [{"zoneId": f"{marker}-{i}", "state": "ACTIVE_SUPPORT"} for i in range(100)]},
                "1h": {"history": [marker * 64 for _ in range(100)]},
            },
            "quality": {"status": "COMPLETE", "reasons": []},
        }

    def test_canonical_roundtrip_dedup_and_key_order(self):
        payload = self.payload()
        reordered = dict(reversed(list(payload.items())))
        first = self.store.put("marketStructureResearch", payload)
        second = self.store.put("marketStructureResearch", reordered)
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(first["sha256"], hashlib.sha256(canonical_json_bytes(payload)).hexdigest())
        self.assertEqual(self.store.resolve(first), payload)
        self.store.checkpoint_manifest()
        manifest = self.store.manifest
        self.assertEqual(manifest["uniqueBlobCount"], 1)
        self.assertEqual(manifest["dedupHitCount"], 1)
        self.assertLess(manifest["compressionRatio"], 1.0)
        self.assertEqual(manifest["payloadKinds"]["marketStructureResearch"]["uniqueBlobCount"], 1)

    def test_identical_canonical_content_deduplicates_across_payload_kinds(self):
        payload = self.payload("K")
        research = self.store.put("marketStructureResearch", payload)
        stage4 = self.store.put("postEntryMarketStructureData", payload)
        self.assertEqual(research["sha256"], stage4["sha256"])
        self.assertEqual(
            len(list((self.store.root / "blobs").rglob("*.json.zst"))), 1
        )
        manifest = self.store.manifest
        self.assertEqual(
            set(manifest["blobIndex"][research["sha256"]]["payloadKinds"]),
            {"marketStructureResearch", "postEntryMarketStructureData"},
        )

    def test_hydrate_returns_mutation_isolated_copies(self):
        ref = self.store.put("marketStructureResearch", self.payload())
        first = self.store.resolve(ref)
        first["quality"]["status"] = "MUTATED"
        second = self.store.resolve(ref)
        self.assertEqual(second["quality"]["status"], "COMPLETE")

    def test_rehome_copies_refs_to_destination_without_inline_tree(self):
        compact = self.store.compact_copy({
            "marketStructureResearch": self.payload("REHOME"),
            "id": 1,
        })
        with tempfile.TemporaryDirectory() as destination_dir:
            destination = ResearchPayloadStore(destination_dir, create=True)
            transferred = self.store.rehome_copy(compact, destination)
            destination.checkpoint_manifest()
            self.assertEqual(transferred, compact)
            self.assertEqual(self.store._cache_size, 0)
            self.assertEqual(destination._cache_size, 0)
            self.assertEqual(
                destination.hydrate_copy(transferred),
                self.store.hydrate_copy(compact),
            )

    def test_concurrent_same_hash_creates_one_blob(self):
        payload = self.payload("C")
        with ThreadPoolExecutor(max_workers=12) as executor:
            refs = list(executor.map(
                lambda _: self.store.put("marketStructureResearch", payload),
                range(32),
            ))
        self.assertEqual(len({ref["sha256"] for ref in refs}), 1)
        self.assertEqual(len(list((self.store.root / "blobs").rglob("*.json.zst"))), 1)
        self.assertEqual(self.store.manifest["dedupHitCount"], 31)

    def test_missing_truncated_wrong_size_and_wrong_sha_fail_closed(self):
        ref = self.store.put("marketStructureResearch", self.payload("D"))
        blob = self.store._blob_path(ref["sha256"])
        original = blob.read_bytes()
        blob.unlink()
        self.store._cache.clear(); self.store._cache_size = 0
        with self.assertRaises(PayloadStoreCorruptionError):
            self.store.resolve(ref)
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(original[: max(1, len(original) // 2)])
        with self.assertRaises(PayloadStoreCorruptionError):
            self.store.resolve(ref)
        blob.write_bytes(original)
        wrong_size = {**ref, "compressedBytes": ref["compressedBytes"] + 1}
        with self.assertRaises(PayloadStoreCorruptionError):
            self.store.resolve(wrong_size)
        wrong_sha = {**ref, "sha256": "0" * 64}
        with self.assertRaises(PayloadStoreCorruptionError):
            self.store.resolve(wrong_sha)

    def test_cache_hit_still_validates_ref_size_metadata(self):
        ref = self.store.put("marketStructureResearch", self.payload("CACHE"))
        self.store.resolve(ref)
        wrong_raw = {**ref, "rawBytes": ref["rawBytes"] + 1}
        wrong_compressed = {
            **ref, "compressedBytes": ref["compressedBytes"] + 1,
        }
        with self.assertRaises(PayloadStoreCorruptionError):
            self.store.resolve(wrong_raw)
        with self.assertRaises(PayloadStoreCorruptionError):
            self.store.resolve(wrong_compressed)

    def test_reference_integrity_scan_does_not_warm_hydration_cache(self):
        compact = self.store.compact_copy({
            "marketStructureResearch": self.payload("NO-CACHE"),
        })
        self.store._cache.clear()
        self.store._cache_size = 0
        self.assertEqual(self.store.validate_references(compact), 1)
        self.assertEqual(self.store._cache_size, 0)
        self.assertEqual(len(self.store._cache), 0)

    def test_integrity_validation_does_not_copy_unused_hydrated_value(self):
        ref = self.store.put("marketStructureResearch", self.payload("NO-COPY"))
        with mock.patch(
            "market_structure_research.payload_store.copy.deepcopy",
            wraps=copy.deepcopy,
        ) as clone:
            self.store.validate_ref_integrity(ref)
        self.assertEqual(clone.call_count, 0)
        self.assertEqual(self.store._cache_size, 0)

    def test_integrity_validation_reads_blob_even_when_hydration_cache_is_warm(self):
        ref = self.store.put("marketStructureResearch", self.payload("CHECK-DISK"))
        self.store.resolve(ref)
        blob = self.store._blob_path(ref["sha256"])
        content = blob.read_bytes()
        blob.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
        with self.assertRaises(PayloadStoreCorruptionError):
            self.store.validate_ref_integrity(ref)

    def test_run_jsonl_integrity_scan_is_streamed_and_cache_cold(self):
        compact = self.store.compact_copy({
            "marketStructureResearch": self.payload("STREAM"),
            "id": 1,
        })
        path = self.run_dir / "timeline.jsonl"
        path.write_text(
            "".join(
                json.dumps({**compact, "id": index}) + "\n"
                for index in range(50)
            ),
            encoding="utf-8",
        )
        self.store.checkpoint_manifest()
        self.store._cache.clear()
        self.store._cache_size = 0
        self.assertEqual(
            validate_run_artifact_references(
                self.run_dir, payload_store=self.store
            ),
            50,
        )
        self.assertEqual(self.store._cache_size, 0)

    def test_independent_store_checkpoints_merge_without_lost_updates(self):
        self.store.checkpoint_manifest()
        first = ResearchPayloadStore(self.run_dir, create=True)
        second = ResearchPayloadStore(self.run_dir, create=False)
        first_ref = first.put("marketStructureResearch", self.payload("ONE"))
        second_ref = second.put("marketStructure", self.payload("TWO"))
        second.checkpoint_manifest()
        first.checkpoint_manifest()
        durable = ResearchPayloadStore(self.run_dir, create=False).manifest
        self.assertEqual(durable["uniqueBlobCount"], 2)
        self.assertEqual(
            set(durable["blobIndex"]),
            {first_ref["sha256"], second_ref["sha256"]},
        )
        self.assertEqual(
            len(list((self.store.root / "blobs").rglob("*.json.zst"))), 2
        )

    def test_resume_repairs_verified_ref_published_before_manifest_checkpoint(self):
        self.store.checkpoint_manifest()
        writer = ResearchPayloadStore(self.run_dir, create=False)
        compact = writer.compact_copy({
            "marketStructureResearch": self.payload("CRASH-WINDOW"),
        })
        (self.run_dir / "timeline.jsonl").write_text(
            json.dumps(compact) + "\n", encoding="utf-8"
        )
        sha = compact["marketStructureResearchRef"]["sha256"]
        self.assertNotIn(
            sha,
            json.loads(self.store.manifest_path.read_text())["blobIndex"],
        )

        resumed = ResearchPayloadStore(self.run_dir, create=False)
        self.assertEqual(
            validate_run_artifact_references(
                self.run_dir, payload_store=resumed
            ),
            1,
        )
        resumed.checkpoint_manifest()
        self.assertIn(
            sha,
            json.loads(self.store.manifest_path.read_text())["blobIndex"],
        )

    def test_tmp_cleanup_and_unreferenced_orphan_are_safe_on_resume(self):
        ref = self.store.put("marketStructureResearch", self.payload("E"))
        self.store.checkpoint_manifest()
        temporary = self.store.root / "blobs" / "aa" / "orphan.json.zst.1.tmp"
        temporary.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(b"partial")
        orphan = self.store.root / "blobs" / "bb" / ("b" * 64 + ".json.zst")
        orphan.parent.mkdir(parents=True, exist_ok=True)
        orphan.write_bytes(b"unreferenced")
        resumed = ResearchPayloadStore(self.run_dir, create=False)
        self.assertFalse(temporary.exists())
        self.assertTrue(orphan.exists())
        self.assertEqual(resumed.resolve(ref), self.payload("E"))

    def test_compact_hydrate_and_mixed_inline_contract(self):
        value = {"candidate": {
            "marketStructureResearch": self.payload("F"),
            "marketStructure": self.payload("BASE"),
            "targetAwareStructure": self.payload("TARGET"),
            "downsideTargetAwareStructure": self.payload("DOWNSIDE"),
        }}
        compact = self.store.compact_copy(value)
        self.assertNotIn("marketStructureResearch", compact["candidate"])
        self.assertIn("marketStructureResearchRef", compact["candidate"])
        self.assertIn("marketStructurePayloadRef", compact["candidate"])
        self.assertIn("targetAwareStructureRef", compact["candidate"])
        self.assertIn("downsideTargetAwareStructureRef", compact["candidate"])
        self.assertEqual(self.store.hydrate_copy(compact), value)
        self.assertEqual(self.store.validate_compact_shape(compact), 4)
        mixed = copy.deepcopy(compact)
        mixed["candidate"]["marketStructureResearch"] = self.payload("F")
        with self.assertRaises(PayloadStoreContractError):
            self.store.compact_copy(mixed)
        with self.assertRaises(PayloadStoreContractError):
            self.store.validate_compact_shape(mixed)

    def test_storage_aware_json_and_jsonl_helpers(self):
        value = {"marketStructureResearch": self.payload("G"), "id": 1}
        json_path = self.run_dir / "artifact.json"
        jsonl_path = self.run_dir / "artifact.jsonl"
        write_json_atomic(json_path, value, payload_store=self.store)
        write_jsonl_atomic(jsonl_path, [value, {**value, "id": 2}], payload_store=self.store)
        self.assertNotIn(
            "marketStructureResearch",
            json.loads(json_path.read_text()),
        )
        self.assertEqual(read_json(json_path, payload_store=self.store), value)
        self.assertEqual(len(read_jsonl(jsonl_path, payload_store=self.store, hydrate=False)), 2)
        self.assertEqual(read_jsonl(jsonl_path, payload_store=self.store)[1]["id"], 2)

    def test_stage4_index_uses_data_ref_and_hydrates_for_callers(self):
        path = self.run_dir / "post_entry_market_structure_raw.jsonl"
        row = {
            "marketStructureRef": "ms:one",
            "symbol": "TESTUSDT",
            "analysisTimeMs": 1,
            "data": self.payload("H"),
        }
        validator = lambda value: self.assertIsInstance(value.get("data"), dict)
        index = PostEntryMarketStructureArtifactStore(
            path, validator=validator, payload_store=self.store
        )
        index.append_if_absent(row)
        durable = json.loads(path.read_text().strip())
        self.assertNotIn("data", durable)
        self.assertEqual(durable["dataRef"]["payloadKind"], "postEntryMarketStructureData")
        self.assertEqual(index.get("ms:one"), row)
        self.store.checkpoint_manifest()
        reopened = PostEntryMarketStructureArtifactStore(
            path, validator=validator,
            payload_store=ResearchPayloadStore(self.run_dir, create=False),
        )
        self.assertEqual(reopened.get("ms:one"), row)

    def test_stage4_feature_path_uses_common_compactor_and_hydrates(self):
        path = self.run_dir / "post_entry_feature_path.jsonl"
        row = {
            "pathSnapshotId": "feature-1",
            "features": {
                "targetAwareStructure": {
                    "zones": [
                        {"zoneId": index, "payload": "x" * 256}
                        for index in range(40)
                    ]
                }
            },
        }
        feature_store = PostEntryFeatureArtifactStore(
            path, payload_store=self.store
        )
        feature_store.append_if_absent(row)
        durable = json.loads(path.read_text(encoding="utf-8"))
        self.assertNotIn("targetAwareStructure", durable["features"])
        self.assertIn("targetAwareStructureRef", durable["features"])
        self.assertEqual(feature_store.get("feature-1"), row)
        self.store.checkpoint_manifest()
        reopened = PostEntryFeatureArtifactStore(
            path,
            payload_store=ResearchPayloadStore(self.run_dir, create=False),
        )
        self.assertEqual(reopened.payloads_in_file_order(), [row])

    def test_25_point_storage_reduction_and_385_point_projection(self):
        heavy = self.payload("R")
        rows = [
            {"effectiveTimeUtc": f"point-{i:02d}", "marketStructureResearch": heavy}
            for i in range(25)
        ]
        inline_bytes = sum(len(canonical_json_bytes(row)) + 1 for row in rows)
        path = self.run_dir / "timeline.jsonl"
        write_jsonl_atomic(path, rows, payload_store=self.store)
        self.store.checkpoint_manifest(observed_point_count=25)
        compact_total = path.stat().st_size + sum(
            blob.stat().st_size for blob in (self.store.root / "blobs").rglob("*.json.zst")
        ) + self.store.manifest_path.stat().st_size
        reduction = 1.0 - compact_total / inline_bytes
        self.assertGreaterEqual(reduction, 0.85)
        projected_385 = compact_total / 25 * 385
        self.assertLess(projected_385, 1_000_000_000)
        projection = self.store.manifest["sizeProjection"]
        self.assertEqual(projection["observedPointCount"], 25)
        self.assertTrue(projection["projected385Under1GiB"])

    def test_acceptance_report_streams_ref_expansion_without_hydration(self):
        repeated = {
            "marketStructureResearch": {
                "marketStructureResearchVersion": "fixture",
                "status": "AVAILABLE",
                "payload": "same-heavy-value-" * 12000,
            }
        }
        rows = [dict(repeated, point=index) for index in range(25)]
        write_jsonl_atomic(
            self.run_dir / "timeline.jsonl", rows, payload_store=self.store
        )
        self.store.checkpoint_manifest(observed_point_count=25)
        with mock.patch.object(
            self.store, "hydrate_copy",
            side_effect=AssertionError("acceptance report hydrate etmemeli"),
        ):
            report = build_storage_acceptance_report(
                self.run_dir, payload_store=self.store, observed_point_count=25
            )
        self.assertEqual(report["observedPointCount"], 25)
        self.assertEqual(report["reportVersion"], "1.1")
        self.assertEqual(
            report["measurementMethod"],
            "STREAMED_SERIALIZED_REF_EXPANSION_BASELINE",
        )
        self.assertEqual(report["referencedPayloadOccurrenceCount"], 25)
        self.assertGreaterEqual(report["reductionRatio"], 0.85)
        self.assertTrue(report["meetsMinimum85PercentReduction"])
        self.assertTrue(report["projected385Under1GiB"])

    def test_25_point_all_family_compaction_and_resume_are_deterministic(self):
        payloads = [self.payload(f"P{index:02d}") for index in range(25)]
        rows = [
            {
                "effectiveTimeUtc": f"point-{index:02d}",
                "decision": "MATCHED" if index % 2 == 0 else "WATCH",
                "marketStructureResearch": payload,
            }
            for index, payload in enumerate(payloads)
        ]
        inline_bytes = sum(
            len(canonical_json_bytes(row)) + 1
            for _family in range(6)
            for row in rows
        )

        def persist(root: Path, *, interrupt_after_ten: bool) -> None:
            store = ResearchPayloadStore(root, create=True)
            if interrupt_after_ten:
                write_jsonl_atomic(
                    root / "timeline.jsonl", rows[:10], payload_store=store
                )
                store.checkpoint_manifest(observed_point_count=10)
                store = ResearchPayloadStore(root, create=False)
            for name in (
                "timeline.jsonl",
                "lifecycle_history.jsonl",
                "candidate_history.jsonl",
                "pareto_history.jsonl",
                "role_policy_episodes.jsonl",
            ):
                write_jsonl_atomic(root / name, rows, payload_store=store)
            stage4 = [
                store.compact_stage4_raw_record({
                    "marketStructureRef": f"ms:{index}",
                    "symbol": "TESTUSDT",
                    "analysisTimeMs": index,
                    "data": payload,
                })
                for index, payload in enumerate(payloads)
            ]
            write_jsonl_atomic(
                root / "post_entry_market_structure_raw.jsonl",
                stage4,
                payload_store=store,
            )
            store.checkpoint_manifest(observed_point_count=25)
            store.lock_path.unlink(missing_ok=True)

        with tempfile.TemporaryDirectory() as uninterrupted_dir, tempfile.TemporaryDirectory() as resumed_dir:
            uninterrupted = Path(uninterrupted_dir)
            resumed = Path(resumed_dir)
            persist(uninterrupted, interrupt_after_ten=False)
            persist(resumed, interrupt_after_ten=True)
            uninterrupted_files = {
                path.relative_to(uninterrupted).as_posix(): path.read_bytes()
                for path in uninterrupted.rglob("*") if path.is_file()
            }
            resumed_files = {
                path.relative_to(resumed).as_posix(): path.read_bytes()
                for path in resumed.rglob("*") if path.is_file()
            }
            uninterrupted_manifest = json.loads(
                uninterrupted_files.pop("research_payload_store/manifest.json")
            )
            resumed_manifest = json.loads(
                resumed_files.pop("research_payload_store/manifest.json")
            )
            # The append-only delta history intentionally records different
            # checkpoint boundaries for interrupted/resumed execution. Logical
            # materialized outputs and final inventory must remain identical.
            uninterrupted_files.pop(
                "research_payload_store/manifest_journal.jsonl"
            )
            resumed_files.pop("research_payload_store/manifest_journal.jsonl")
            self.assertEqual(uninterrupted_files, resumed_files)
            for field in (
                "blobIndex", "uniqueBlobCount", "rawBytesTotal",
                "compressedBytesTotal", "payloadKinds",
            ):
                self.assertEqual(
                    uninterrupted_manifest[field], resumed_manifest[field], field
                )
            self.assertGreater(
                resumed_manifest["dedupHitCount"],
                uninterrupted_manifest["dedupHitCount"],
            )
            self.assertTrue(
                uninterrupted_manifest["sizeProjection"][
                    "projected385Under1GiB"
                ]
            )
            self.assertTrue(
                resumed_manifest["sizeProjection"][
                    "projected385Under1GiB"
                ]
            )
            compact_bytes = sum(len(value) for value in uninterrupted_files.values())
            self.assertGreaterEqual(1.0 - compact_bytes / inline_bytes, 0.85)

            for relative, encoded in uninterrupted_files.items():
                if not relative.endswith((".json", ".jsonl")):
                    continue
                values = (
                    [json.loads(line) for line in encoded.decode().splitlines() if line]
                    if relative.endswith(".jsonl")
                    else [json.loads(encoded)]
                )
                for value in values:
                    serialized = canonical_json_bytes(value)
                    self.assertNotIn(b'"marketStructureResearch":{', serialized)
                    if relative.endswith("post_entry_market_structure_raw.jsonl"):
                        self.assertNotIn(b'"data":{', serialized)

            reopened = ResearchPayloadStore(uninterrupted, create=False)
            hydrated = read_jsonl(
                uninterrupted / "timeline.jsonl", payload_store=reopened
            )
            self.assertEqual(hydrated, rows)

    def test_stage5_fails_closed_before_analysis_when_referenced_blob_is_missing(self):
        fixture = Path(__file__).resolve().parent / "fixtures" / "post_entry_stage4_example_v1"
        feature_path = self.run_dir / "post_entry_feature_path.jsonl"
        raw_path = self.run_dir / "post_entry_market_structure_raw.jsonl"
        shutil.copy2(fixture / feature_path.name, feature_path)
        (self.run_dir / "run_metadata.json").write_text(
            json.dumps({
                "mode": "BATCH_HISTORICAL",
                "artifactStorage": artifact_storage_contract(),
            }),
            encoding="utf-8",
        )
        raw_store = PostEntryMarketStructureArtifactStore(
            raw_path,
            validator=validate_market_structure_raw_record,
            payload_store=self.store,
        )
        source_rows = [
            json.loads(line)
            for line in (fixture / raw_path.name).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        raw_store.append_many(source_rows)
        self.store.checkpoint_manifest()
        first_ref = json.loads(raw_path.read_text(encoding="utf-8").splitlines()[0])["dataRef"]
        self.store._blob_path(first_ref["sha256"]).unlink()
        self.store._cache.clear()
        self.store._cache_size = 0
        with self.assertRaises(PayloadStoreCorruptionError):
            load_and_validate_stage4_inputs(feature_path, raw_path)

    def test_storage_contract_rejects_legacy_and_mismatch(self):
        with self.assertRaises(PayloadStoreContractError):
            validate_artifact_storage_contract(None)
        invalid = artifact_storage_contract()
        invalid["codec"] = "gzip"
        with self.assertRaises(PayloadStoreContractError):
            validate_artifact_storage_contract(invalid)
        with self.assertRaises(PayloadStoreContractError):
            self.store.validate_references({
                "marketStructureResearch": self.payload("INLINE")
            })
        with self.assertRaises(PayloadStoreContractError):
            self.store.validate_references({
                "marketStructureRef": "ms:inline",
                "data": self.payload("RAW"),
            })


if __name__ == "__main__":
    unittest.main()
