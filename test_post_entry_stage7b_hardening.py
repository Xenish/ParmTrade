"""Stage-7B canonical durable simulation-summary reconciliation regression tests."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from post_entry_stage7_test_helpers import copy_stage45_inputs, frozen_stage7_config_and_policies, load_jsonl
from post_entry_research.policy_simulator.artifacts import POLICY_SIMULATIONS_FILENAME
from post_entry_research.policy_simulator.batch import load_and_validate_policy_simulation_outputs, run_policy_simulation_batch


def _write(path, rows):
    Path(path).write_text("\n".join(json.dumps(row, sort_keys=True, separators=(",", ":")) for row in rows) + "\n")


class Stage7BCanonicalSummaryTest(unittest.TestCase):
    def _fixture(self):
        td = tempfile.TemporaryDirectory(); root = Path(td.name); copy_stage45_inputs(root)
        config, policies = frozen_stage7_config_and_policies(); run_policy_simulation_batch(run_dir=root, policies=policies, config=config)
        return td, root, config

    def _mutate(self, mutate):
        td, root, config = self._fixture(); self.addCleanup(td.cleanup)
        path = root / POLICY_SIMULATIONS_FILENAME; rows = load_jsonl(path); mutate(rows); _write(path, rows)
        with self.assertRaises(Exception): load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_exit_reason_and_last_leg_mutation_rejected(self):
        self._mutate(lambda rows: (rows[0].update(exitReason="FAKE_EXIT"), rows[0]["legSummaries"][-1].update(exitReason="FAKE_EXIT")))

    def test_raw_exit_and_ambiguity_exclusion_mutations_rejected(self):
        self._mutate(lambda rows: rows[0].update(rawExitReason="FAKE_RAW", ambiguousBothHit=True, excludedFromStatistics=True))

    def test_noop_anchor_and_position_fraction_mutations_rejected(self):
        def mutate(rows):
            sim = next(row for row in rows if row["policyId"] == "NO_OP_V1")
            sim["evaluationAnchorPathSnapshotId"] = "TESTUSDT-STAGE4:1785949200000"; sim["maxPositionFraction"] = .5
        self._mutate(mutate)

    def test_cost_net_pair_and_leg_entry_mutation_rejected(self):
        def mutate(rows):
            sim = next(row for row in rows if row["policyId"] == "SCRIPTED_LONG_EXIT_SHORT_ENTRY")
            sim["executionCostPct"] += 10; sim["netReturnPct"] -= 10
            sim["legSummaries"][0]["entryPrice"] += .25
        self._mutate(mutate)

    def test_valid_frozen_summary_passes_for_noop_partial_and_short(self):
        td, root, config = self._fixture(); self.addCleanup(td.cleanup)
        simulations, _events, _summary = load_and_validate_policy_simulation_outputs(run_dir=root, config=config)
        self.assertEqual({row["policyId"] for row in simulations}, {"NO_OP_V1", "FIXED_TPSL_PARITY_V1", "SCRIPTED_EXIT_T30", "SCRIPTED_PARTIAL_T30_EXIT_T60", "SCRIPTED_LONG_EXIT_SHORT_ENTRY"})


if __name__ == "__main__": unittest.main()
