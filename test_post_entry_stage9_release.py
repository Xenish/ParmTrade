"""Stage-9 real producer, evidence, whitelist and final-lock regression tests."""
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from post_entry_research.release import (
    RELEASE_LOCK_FILENAME, RELEASE_MANIFEST_FILENAME, ReleaseIntegrityError,
    build_test_manifest, clean_room_acceptance, create_project_release_zip,
    determinism_audit, finalize_release, package_security_audit,
    prepare_frozen_e2e_fixture, run_release_pipeline,
)


class Stage9ReleaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.project = Path(__file__).resolve().parent
        cls.fixture = prepare_frozen_e2e_fixture(cls.root / "fixture", project_root=cls.project)
        cls.release = cls.root / "release"
        cls.preflight = run_release_pipeline(
            fixture_dir=cls.fixture, release_dir=cls.release, project_root=cls.project,
        )

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_real_producer_preflight_is_evidence_derived(self):
        self.assertEqual(self.preflight["status"], "PASS")
        self.assertEqual(self.preflight["producerE2E"]["stageStatus"], {
            "4": "PASS", "5": "PASS", "6": "PASS", "7": "PASS", "8": "PASS",
        })
        self.assertEqual(self.preflight["producerE2E"]["stage8ResultStatus"], "COMPLETE")
        self.assertGreaterEqual(self.preflight["producerE2E"]["lifecycleCount"], 30)

    def test_resume_requires_identical_input_hashes(self):
        label = self.fixture / "post_entry_future_labels.jsonl"
        original = label.read_bytes(); label.write_text("{}\n", encoding="utf-8")
        try:
            with self.assertRaises(ReleaseIntegrityError):
                run_release_pipeline(
                    fixture_dir=self.fixture, release_dir=self.release,
                    project_root=self.project, resume=True,
                )
        finally:
            label.write_bytes(original)

    def test_dynamic_leakage_canaries_pass(self):
        audit = json.loads((self.release / "cross_artifact_audit.json").read_text(encoding="utf-8"))
        dynamic = audit["dynamicLeakage"]
        self.assertEqual(dynamic["status"], "PASS")
        self.assertTrue(all(dynamic["checks"].values()))

    def test_real_pipeline_a_b_determinism(self):
        audit = determinism_audit(project_root=self.project)
        self.assertEqual(audit["status"], "PASS")
        self.assertTrue(audit["byteIdentical"])
        self.assertEqual(audit["auditType"], "REAL_SYNTHETIC_PRODUCER_REBUILD_A_B")

    def test_project_package_exact_whitelist_and_extra_file_failure(self):
        archive = create_project_release_zip(
            project_root=self.project, destination=self.root / "project.zip",
        )
        clean = clean_room_acceptance(archive=archive)
        self.assertEqual(clean["status"], "PASS")
        self.assertTrue(clean["exactFileSet"])
        with zipfile.ZipFile(archive, "a") as zf:
            zf.writestr(f"{self.project.name}/historical_runs/generated__run-999/extra.json", "{}")
        dirty = clean_room_acceptance(archive=archive)
        self.assertEqual(dirty["status"], "FAIL")
        self.assertFalse(dirty["exactFileSet"])

    def test_final_manifest_hashes_all_audits_and_lock_is_last_contract(self):
        archive = create_project_release_zip(
            project_root=self.project, destination=self.root / "final-project.zip",
        )
        clean = clean_room_acceptance(archive=archive)
        tests = build_test_manifest(self.project, execute=False)
        tests["groups"] = [
            {"name": name, "status": "PASS", "runCount": 1, "passCount": 1,
             "failCount": 0, "skipCount": 0, "durationMs": 1, "returnCode": 0}
            for name in ("critical_stage7b_smoke", "stage8_final", "stage9_final")
        ]
        tests["status"] = "PASS"
        determinism = {"status": "PASS", "byteIdentical": True}
        security = package_security_audit(self.project)
        manifest = finalize_release(
            release_dir=self.release, project_root=self.project,
            preflight=self.preflight, determinism=determinism,
            test_manifest=tests, security_audit=security,
            clean_room=clean, project_archive=archive,
        )
        self.assertEqual(manifest["releaseStatus"], "PASS")
        self.assertEqual(manifest["releaseType"], "PRODUCTION_DECISION_CHANGE")
        self.assertTrue(manifest["legacyLongProductionBehaviorChanged"])
        self.assertEqual(
            manifest["productionDecisionChanges"][0]["promotionState"],
            "PRODUCTION_ACTIVE",
        )
        self.assertEqual(
            manifest["productionDecisionChanges"][0]["activeLifecycleMigration"],
            "RESET_ON_ELIGIBILITY_VERSION_CHANGE",
        )
        self.assertEqual(manifest["promotionState"], "RESEARCH_ONLY")
        for name in ("post_entry_stage9_test_manifest.json", "package_security_audit.json", "clean_room_acceptance.json", "determinism_audit.json"):
            self.assertIn(name, manifest["artifactHashes"])
        lock = json.loads((self.release / RELEASE_LOCK_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual(lock["releaseManifestSha256"], __import__("hashlib").sha256((self.release / RELEASE_MANIFEST_FILENAME).read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
