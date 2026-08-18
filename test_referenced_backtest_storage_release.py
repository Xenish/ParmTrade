from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from market_structure_research.payload_store import STORAGE_SCHEMA_VERSION
from post_entry_research.derived_config import (
    POST_ENTRY_DERIVED_ENGINE_VERSION,
    POST_ENTRY_DERIVED_SCHEMA_VERSION,
)
from post_entry_research.future_label_config import (
    POST_ENTRY_FUTURE_LABEL_ENGINE_VERSION,
    POST_ENTRY_FUTURE_LABEL_SCHEMA_VERSION,
)
from post_entry_research.version import (
    POST_ENTRY_ENGINE_VERSION,
    POST_ENTRY_SCHEMA_VERSION,
)


ROOT = Path(__file__).resolve().parent
MANIFEST_PATH = ROOT / "REFERENCED_BACKTEST_STORAGE_RELEASE_MANIFEST.json"
FULL_STAGE_ARCHIVE = ROOT / "fixtures" / "referenced_backtest_full_stage_v1.zip"


def _isolated_json(code: str, run_dir: Path):
    completed = subprocess.run(
        [sys.executable, "-c", code, str(run_dir)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"Isolated acceptance validator failed ({completed.returncode}): "
            f"{completed.stderr}"
        )
    return json.loads(completed.stdout)


class ReferencedBacktestStorageReleaseTest(unittest.TestCase):
    def test_phase1_release_manifest_is_frozen_historical_evidence(self):
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        storage = manifest["storage"]
        self.assertEqual(storage["implementationVersion"], "1.0.1")
        self.assertEqual(storage["storageSchemaVersion"], "1.0")
        self.assertEqual(
            storage["contractHash"],
            "57b63b889565e20909716990fc35592cdcca12e640644411d240a209324a22e3",
        )
        self.assertEqual(storage["cacheBytes"], 268435456)
        self.assertEqual(STORAGE_SCHEMA_VERSION, "2.0")
        self.assertNotEqual(storage["storageSchemaVersion"], STORAGE_SCHEMA_VERSION)
        self.assertEqual(
            manifest["stageVersions"],
            {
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

    def test_phase1_dependency_and_attestation_are_frozen(self):
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("zstandard>=0.23,<1", requirements.splitlines())

    def test_release_locks_are_fail_closed(self):
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        self.assertFalse(manifest["storage"]["legacyInlineSupported"])
        self.assertFalse(manifest["storage"]["mixedInlineAndReferenceAllowed"])
        self.assertEqual(
            manifest["acceptanceLocks"]["missingOrCorruptBlob"], "FAIL_CLOSED"
        )
        self.assertGreaterEqual(
            manifest["acceptanceLocks"]["minimum25PointReduction"], 0.85
        )
        self.assertLess(
            manifest["frozenCompactFixture"]["projected385PointBytes"],
            manifest["acceptanceLocks"]["maximumProjected385PointBytes"],
        )

    def test_actual_25_point_phase1_archive_is_attested_without_runtime_open(self):
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        acceptance = manifest["actual25PointFullStageAcceptance"]
        self.assertEqual(
            hashlib.sha256(FULL_STAGE_ARCHIVE.read_bytes()).hexdigest(),
            acceptance["archiveSha256"],
        )
        with tempfile.TemporaryDirectory() as temporary:
            with zipfile.ZipFile(FULL_STAGE_ARCHIVE) as archive:
                archive.extractall(temporary)
            run_dir = Path(temporary) / "referenced_backtest_full_stage_v1"
            attestation_path = run_dir / "acceptance_attestation.json"
            frozen = json.loads(attestation_path.read_text())
            metadata = json.loads((run_dir / "run_metadata.json").read_text())
            self.assertEqual(metadata["status"], "COMPLETED")
            self.assertEqual(metadata["benchmarkScope"], "FULL_RUN")
            self.assertGreaterEqual(metadata["resumeCount"], 1)
            self.assertEqual(
                metadata["codeSourceHash"], acceptance["codeSourceHash"]
            )
            self.assertEqual(
                frozen["codeSourceHash"], acceptance["codeSourceHash"]
            )
            self.assertTrue(all(frozen["researchFeatureFlags"].values()))
            self.assertEqual(
                frozen["researchFeatureFlags"],
                metadata["modelMetadata"][
                    "marketStructureResearchFeatureFlags"
                ],
            )
            self.assertEqual(frozen["pointCount"], 25)
            for relative, expected in frozen["fileSha256"].items():
                self.assertEqual(
                    hashlib.sha256((run_dir / relative).read_bytes()).hexdigest(),
                    expected,
                )
            measured = frozen["storageAcceptance"]
            self.assertEqual(
                frozen["checkedReferenceOccurrenceCount"],
                acceptance["checkedReferenceOccurrenceCount"],
            )
            self.assertGreaterEqual(
                measured["reductionRatio"],
                manifest["acceptanceLocks"]["minimum25PointReduction"],
            )
            self.assertLess(
                measured["projected385PointBytes"],
                manifest["acceptanceLocks"]["maximumProjected385PointBytes"],
            )


if __name__ == "__main__":
    unittest.main()
