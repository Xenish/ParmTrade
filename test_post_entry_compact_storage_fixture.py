from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

from market_structure_research.payload_store import (
    ResearchPayloadStore,
    validate_artifact_storage_contract,
)
from post_entry_research.collector import validate_post_entry_feature_record
from post_entry_research.derived import (
    load_and_validate_stage4_inputs,
    load_and_validate_stage5_outputs,
)
from post_entry_research.future_labels import load_and_validate_stage6_outputs
from post_entry_research.version import (
    POST_ENTRY_ENGINE_VERSION,
    POST_ENTRY_SCHEMA_VERSION,
)


ROOT = Path(__file__).resolve().parent
FIXTURE = ROOT / "fixtures" / "post_entry_compact_stage456_v1"
LEGACY_STAGE4 = ROOT / "fixtures" / "post_entry_stage4_example_v1"


def _jsonl(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


class CompactStage456FrozenFixtureTest(unittest.TestCase):
    def test_frozen_file_hashes_and_storage_identity(self):
        metadata = json.loads(
            (FIXTURE / "fixture_metadata.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            metadata["fixtureVersion"], "post-entry-compact-stage456-v2.0.0"
        )
        validate_artifact_storage_contract(metadata["storageContract"])
        for relative, expected in metadata["fileSha256"].items():
            actual = hashlib.sha256((FIXTURE / relative).read_bytes()).hexdigest()
            self.assertEqual(actual, expected, relative)

    def test_stage4_index_is_reference_only_and_semantically_exact(self):
        store = ResearchPayloadStore(FIXTURE, create=False)
        compact_rows = _jsonl(FIXTURE / "post_entry_market_structure_raw.jsonl")
        self.assertEqual(len(compact_rows), 16)
        self.assertTrue(all("data" not in row and "dataRef" in row for row in compact_rows))
        hydrated = [store.hydrate_stage4_raw_record(row) for row in compact_rows]
        self.assertEqual(
            hydrated,
            _jsonl(LEGACY_STAGE4 / "post_entry_market_structure_raw.jsonl"),
        )
        manifest = store.manifest
        self.assertEqual(manifest["uniqueBlobCount"], 16)
        self.assertLess(manifest["compressionRatio"], 1.0)
        self.assertTrue(manifest["sizeProjection"]["projected385Under1GiB"])

    def test_current_stage4_envelope_and_lazy_stage5_mapping(self):
        features, raw_by_ref = load_and_validate_stage4_inputs(
            FIXTURE / "post_entry_feature_path.jsonl",
            FIXTURE / "post_entry_market_structure_raw.jsonl",
        )
        self.assertEqual(len(features), 17)
        self.assertTrue(all(
            row["schemaVersion"] == POST_ENTRY_SCHEMA_VERSION
            and row["engineVersion"] == POST_ENTRY_ENGINE_VERSION
            for row in features
        ))
        for row in features:
            validate_post_entry_feature_record(row)
        # Preflight validates every blob without materializing the whole raw map.
        self.assertEqual(raw_by_ref._payload_store._cache_size, 0)
        first_ref = next(iter(raw_by_ref))
        self.assertIsInstance(raw_by_ref[first_ref]["data"], dict)
        self.assertGreater(raw_by_ref._payload_store._cache_size, 0)

    def test_stage5_and_stage6_current_outputs_validate_end_to_end(self):
        derived, derived_summary = load_and_validate_stage5_outputs(run_dir=FIXTURE)
        labels, label_summary = load_and_validate_stage6_outputs(run_dir=FIXTURE)
        self.assertEqual(len(derived), 17)
        self.assertEqual(len(labels), 17)
        self.assertEqual(derived_summary["schemaVersion"], "1.4")
        self.assertEqual(derived_summary["engineVersion"], "1.4-shadow")
        self.assertEqual(label_summary["schemaVersion"], "1.1")
        self.assertEqual(label_summary["engineVersion"], "1.1-research")
        self.assertIn("inputMarketStructureIndexSha256", derived_summary)
        self.assertNotIn("inputMarketStructureArtifactSha256", derived_summary)


if __name__ == "__main__":
    unittest.main()
