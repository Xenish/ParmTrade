from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import main
from generate_append_only_phase2_acceptance_fixture import build as build_fixture
from market_breadth import iter_market_panel_rows
from market_structure_research.journal import RUN_STORAGE_SCHEMA_VERSION, TimelineJournal
from market_structure_research.lifecycle_storage import (
    LIFECYCLE_STORAGE_SCHEMA_VERSION,
    is_normalized_lifecycle_record,
    materialize_lifecycle_tree,
)
from market_structure_research.payload_store import (
    ARTIFACT_STORAGE_CONTRACT_HASH,
    ResearchPayloadStore,
    validate_artifact_storage_contract,
    validate_run_artifact_references,
)
from post_entry_research.derived import (
    load_and_validate_stage4_inputs,
    load_and_validate_stage5_outputs,
)
from post_entry_research.derived_config import (
    POST_ENTRY_DERIVED_ENGINE_VERSION,
    POST_ENTRY_DERIVED_SCHEMA_VERSION,
)
from post_entry_research.future_label_config import (
    POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION,
    POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION,
)
from post_entry_research.future_labels import load_and_validate_stage6_outputs
from post_entry_research.version import POST_ENTRY_ENGINE_VERSION, POST_ENTRY_SCHEMA_VERSION


ROOT = Path(__file__).resolve().parent
MANIFEST_PATH = ROOT / "APPEND_ONLY_CHECKPOINT_PHASE2_RELEASE_MANIFEST.json"
ARCHIVE_PATH = ROOT / "fixtures" / "append_only_phase2_full_stage_v1.zip"
ARCHIVE_ROOT = "append_only_phase2_full_stage_v1"


def _jsonl(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class AppendOnlyCheckpointPhase2ReleaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        cls.temporary = tempfile.TemporaryDirectory()
        with zipfile.ZipFile(ARCHIVE_PATH) as archive:
            archive.extractall(cls.temporary.name)
        cls.run_dir = Path(cls.temporary.name) / ARCHIVE_ROOT
        cls.attestation = json.loads(
            (cls.run_dir / "acceptance_attestation.json").read_text(encoding="utf-8")
        )
        cls.metadata = json.loads(
            (cls.run_dir / "run_metadata.json").read_text(encoding="utf-8")
        )
        cls.store = ResearchPayloadStore(cls.run_dir, create=False)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def test_release_identities_and_domain_versions_are_frozen(self):
        self.assertEqual(
            self.manifest["status"],
            "IMPLEMENTED_AUTOMATED_FULL_STAGE_ACCEPTANCE_PASSED",
        )
        storage = self.manifest["storage"]
        self.assertEqual(storage["runStorageSchemaVersion"], RUN_STORAGE_SCHEMA_VERSION)
        self.assertEqual(
            storage["lifecycleStorageSchemaVersion"],
            LIFECYCLE_STORAGE_SCHEMA_VERSION,
        )
        self.assertEqual(
            storage["artifactStorageContractHash"], ARTIFACT_STORAGE_CONTRACT_HASH
        )
        self.assertEqual(
            self.manifest["domainVersions"],
            {
                "productionConfigHash": main.build_config_hash(),
                "stage4": {
                    "schemaVersion": POST_ENTRY_SCHEMA_VERSION,
                    "engineVersion": POST_ENTRY_ENGINE_VERSION,
                },
                "stage5": {
                    "schemaVersion": POST_ENTRY_DERIVED_SCHEMA_VERSION,
                    "engineVersion": POST_ENTRY_DERIVED_ENGINE_VERSION,
                },
                "stage6": {
                    "schemaVersion": POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION,
                    "engineVersion": POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION,
                },
            },
        )
        self.assertFalse(storage["legacyPhase1ResumeSupported"])
        self.assertFalse(storage["legacyPhase1EvaluationSourceSupported"])

    def test_archive_and_every_attested_source_file_are_exact(self):
        acceptance = self.manifest["actual25PointFullStageAcceptance"]
        self.assertEqual(_sha(ARCHIVE_PATH), acceptance["archiveSha256"])
        self.assertEqual(ARCHIVE_PATH.stat().st_size, acceptance["archiveBytes"])
        for relative, expected in self.attestation["fileSha256"].items():
            self.assertEqual(_sha(self.run_dir / relative), expected, relative)
        self.assertEqual(self.metadata["status"], "COMPLETED")
        self.assertEqual(self.metadata["benchmarkScope"], "FULL_RUN")
        self.assertEqual(self.metadata["datasetRole"], "SMOKE_INTEGRITY_RERUN")
        self.assertTrue(all(self.attestation["researchFeatureFlags"].values()))
        validate_artifact_storage_contract(self.metadata["artifactStorage"])

    def test_journals_replay_and_point_checkpoint_links_are_one_to_one(self):
        replay = TimelineJournal(self.run_dir, create=False).replay(
            recover_tail=False, payload_store=self.store
        )
        completed = [
            envelope
            for envelope in replay.envelopes
            if envelope["recordStatus"] == "COMPLETED"
        ]
        self.assertEqual(len(replay.timeline), 25)
        self.assertEqual(len(completed), 25)
        self.assertEqual(len(replay.envelopes), 25)
        timeline_shas = {envelope["entrySha256"] for envelope in completed}
        metrics = _jsonl(self.run_dir / "point_checkpoint_metrics.jsonl")
        self.assertEqual(len(metrics), 25)
        self.assertEqual(
            {row["timelineEntrySha256"] for row in metrics}, timeline_shas
        )
        manifest_rows = _jsonl(
            self.run_dir / "research_payload_store" / "manifest_journal.jsonl"
        )
        point_rows = [row for row in manifest_rows if row.get("checkpoint")]
        self.assertEqual(len(point_rows), 25)
        self.assertEqual(
            {
                row["checkpoint"]["timelineEntrySha256"]
                for row in point_rows
            },
            timeline_shas,
        )
        self.assertEqual(
            validate_run_artifact_references(
                self.run_dir, payload_store=self.store
            ),
            self.attestation["checkedReferenceOccurrenceCount"],
        )

    def test_lifecycle_files_are_physically_normalized_and_logically_hydratable(self):
        paths = [
            self.run_dir / "lifecycle_history.json",
            self.run_dir / "long_lifecycle_history.json",
            *sorted((self.run_dir / "candidate_variants").glob("*/lifecycle_history.json")),
            *sorted((self.run_dir / "pareto_selection").glob("*/lifecycle_history.json")),
        ]
        count = 0

        def visit(value):
            nonlocal count
            if isinstance(value, dict):
                if is_normalized_lifecycle_record(value):
                    count += 1
                    self.assertNotIn("initialSnapshot", value)
                for child in value.values():
                    visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)

        for path in paths:
            if not path.exists():
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            visit(payload)
            materialize_lifecycle_tree(payload, self.store, mode="FULL")
        expected = self.attestation["lifecycleNormalization"]
        self.assertEqual(count, expected["normalizedLifecycleRecordCount"])
        self.assertGreater(
            expected["deduplicatedInitialSnapshotCoreOccurrenceCount"], 0
        )

    def test_preentry_chunks_and_stage4_through_stage6_validate_end_to_end(self):
        panel_index = _jsonl(
            self.run_dir / "research_market_context" / "market_panel.jsonl"
        )
        self.assertEqual(len(panel_index), 25)
        self.assertTrue(all("marketPanelChunkRef" in row for row in panel_index))
        panel_rows = list(iter_market_panel_rows(
            self.run_dir / "research_market_context" / "market_panel.jsonl",
            self.store,
        ))
        self.assertEqual(len(panel_rows), 13250)

        features, raw_by_ref = load_and_validate_stage4_inputs(
            self.run_dir / "post_entry_feature_path.jsonl",
            self.run_dir / "post_entry_market_structure_raw.jsonl",
        )
        self.assertEqual(len(features), 255)
        self.assertEqual(len(raw_by_ref), 231)
        derived, _ = load_and_validate_stage5_outputs(run_dir=self.run_dir)
        labels, _ = load_and_validate_stage6_outputs(run_dir=self.run_dir)
        self.assertEqual(len(derived), 255)
        self.assertEqual(len(labels), 255)
        for stage in self.manifest["finalizationStagesRequired"]:
            self.assertEqual(
                self.metadata["finalization"]["stages"][stage]["status"],
                "COMPLETED",
            )

    def test_reduction_projection_and_deterministic_reproducer_are_locked(self):
        acceptance = self.manifest["actual25PointFullStageAcceptance"]
        measured = self.attestation["storageAcceptance"]
        locks = self.manifest["acceptanceLocks"]
        self.assertGreaterEqual(
            measured["reductionRatio"], locks["minimum25PointReduction"]
        )
        self.assertLess(
            measured["projected385PointBytes"],
            locks["maximumProjected385PointBytes"],
        )
        self.assertTrue(measured["projected385Under1GiB"])
        self.assertEqual(
            measured["compactRunBytes"], acceptance["compactRunBytes"]
        )
        self.assertEqual(
            measured["projected385PointBytes"],
            acceptance["projected385PointBytes"],
        )

        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / self.attestation["sourceRunId"]
            source.mkdir()
            for child in self.run_dir.iterdir():
                if child.name == "acceptance_attestation.json":
                    continue
                target = source / child.name
                if child.is_dir():
                    import shutil

                    shutil.copytree(child, target)
                else:
                    target.write_bytes(child.read_bytes())
            regenerated = Path(temporary) / "regenerated.zip"
            build_fixture(source, regenerated)
            self.assertEqual(_sha(regenerated), acceptance["archiveSha256"])


if __name__ == "__main__":
    unittest.main()
