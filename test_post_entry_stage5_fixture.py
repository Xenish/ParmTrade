import copy
import hashlib
import json
import unittest
from pathlib import Path

from post_entry_phase_adapter import MainMarketPhaseReplayAdapter
from post_entry_research.derived import (
    build_post_entry_derived_rows,
    load_and_validate_stage4_inputs,
    validate_lifecycle_derived_sequence,
    validate_post_entry_derived_record,
    validate_post_entry_derived_summary,
)
from post_entry_research.derived_artifacts import sha256_file

ROOT=Path(__file__).resolve().parent
STAGE4=ROOT/'fixtures/post_entry_stage4_example_v1'
STAGE5=ROOT/'fixtures/post_entry_stage5_derived_v1'

class Stage5FrozenFixtureTest(unittest.TestCase):
    def test_frozen_fixture_semantic_and_exact_rebuild_parity(self):
        metadata=json.loads((STAGE5/'fixture_metadata.json').read_text())
        self.assertEqual(metadata['fixtureVersion'],'post-entry-stage5-derived-v1.1')
        self.assertEqual(metadata['inputFeatureArtifactSha256'],sha256_file(STAGE4/'post_entry_feature_path.jsonl'))
        self.assertEqual(metadata['inputMarketStructureArtifactSha256'],sha256_file(STAGE4/'post_entry_market_structure_raw.jsonl'))
        for name, expected in metadata['fileSha256'].items():
            self.assertEqual(sha256_file(STAGE5/name),expected)

        feature_rows, raw_by_ref = load_and_validate_stage4_inputs(
            STAGE4/'post_entry_feature_path.jsonl', STAGE4/'post_entry_market_structure_raw.jsonl'
        )
        derived=[json.loads(x) for x in (STAGE5/'post_entry_derived_path.jsonl').read_text().splitlines()]
        self.assertEqual(len(derived),17)
        self.assertEqual([r['pathSnapshotId'] for r in derived],[r['pathSnapshotId'] for r in feature_rows])
        for row in derived: validate_post_entry_derived_record(row)
        validate_lifecycle_derived_sequence(derived)

        rebuilt=build_post_entry_derived_rows(feature_rows,raw_by_ref,phase_adapter=MainMarketPhaseReplayAdapter())
        # V1.2 is additive: preserve the frozen V1.1 payload exactly after
        # removing the research-only structureInteraction surface and restoring
        # the legacy version envelope.
        legacy_projection=[]
        for row in rebuilt:
            projected=copy.deepcopy(row)
            projected.pop("structureInteraction",None)
            projected["schemaVersion"]="1.1"
            projected["engineVersion"]="1.1-shadow"
            legacy_projection.append(projected)
        self.assertEqual(legacy_projection,derived)
        self.assertEqual(derived[0]['currentReturnPct'],0.0)
        self.assertEqual(derived[0]['runningState']['runningMfePct'],0.0)
        self.assertEqual(derived[0]['runningState']['runningMaePct'],0.0)
        self.assertAlmostEqual(derived[-1]['runningState']['runningMfePct'],metadata['finalRunningMfePct'])
        self.assertAlmostEqual(derived[-1]['runningState']['runningMaePct'],metadata['finalRunningMaePct'])
        self.assertEqual(derived[-1]['temporalMarketPhase']['phase'],metadata['finalTemporalMarketPhase'])

        summary=json.loads((STAGE5/'post_entry_derived_summary.json').read_text())
        validate_post_entry_derived_summary(
            summary,
            feature_path=STAGE4/'post_entry_feature_path.jsonl',
            raw_path=STAGE4/'post_entry_market_structure_raw.jsonl',
            derived_path=STAGE5/'post_entry_derived_path.jsonl',
        )
        self.assertEqual(summary['derivedRowCount'],17)
        self.assertEqual(summary['deltaAvailabilityCounts'],{'15m':16,'30m':15,'60m':13})

if __name__=='__main__': unittest.main()
