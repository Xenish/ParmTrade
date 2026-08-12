from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

import tp_sl

from post_entry_research.derived_artifacts import sha256_file
from post_entry_research.policy_simulator.artifacts import (
    POLICY_EVENTS_FILENAME,
    POLICY_SIMULATIONS_FILENAME,
    POLICY_SUMMARY_FILENAME,
)
from post_entry_research.policy_simulator.batch import (
    PolicySimulationIntegrityError,
    load_and_validate_policy_simulation_outputs,
    run_policy_simulation_batch,
)
from post_entry_research.policy_simulator.config import (
    PolicySimulationConfig,
    policy_execution_config_hash,
)
from post_entry_research.policy_simulator.execution import (
    EVENT_MARKET_EXIT,
    EVENT_ORDER_UPDATED,
    EVENT_POLICY_DECISION,
    EVENT_POSITION_CLOSED,
    EVENT_POSITION_OPENED,
    EVENT_TAKE_PROFIT_HIT,
    deterministic_simulation_id,
    simulate_policy_for_lifecycle,
    validate_policy_event_record,
)
from post_entry_research.policy_simulator.policies import FixedTpSlPolicyAdapter
from post_entry_stage7_test_helpers import (
    copy_stage45_inputs,
    frozen_stage7_config_and_policies,
    load_jsonl,
    mutated_source,
)


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("\n".join(_canonical(row) for row in rows) + "\n", encoding="utf-8")


class Stage7ADurableBindingHardeningTest(unittest.TestCase):
    def _prepare(self, td: str):
        root = Path(td)
        copy_stage45_inputs(root)
        config, policies = frozen_stage7_config_and_policies()
        run_policy_simulation_batch(run_dir=root, policies=policies, config=config)
        return root, config

    def _rows(self, root: Path):
        return (
            load_jsonl(root / POLICY_SIMULATIONS_FILENAME),
            load_jsonl(root / POLICY_EVENTS_FILENAME),
        )

    def _refresh_summary_hashes(self, root: Path) -> None:
        path = root / POLICY_SUMMARY_FILENAME
        summary = json.loads(path.read_text(encoding="utf-8"))
        summary["simulationArtifactSha256"] = sha256_file(root / POLICY_SIMULATIONS_FILENAME)
        summary["eventArtifactSha256"] = sha256_file(root / POLICY_EVENTS_FILENAME)
        path.write_text(_canonical(summary), encoding="utf-8")

    @staticmethod
    def _sim(rows: list[dict], policy_id: str) -> dict:
        return next(row for row in rows if row["policyId"] == policy_id)

    @staticmethod
    def _events_for(rows: list[dict], sim_id: str) -> list[dict]:
        return [row for row in rows if row["simulationId"] == sim_id]

    def test_01_orphan_event_rejected_even_with_summary_sha_refreshed(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            sims, events = self._rows(root)
            orphan = copy.deepcopy(events[0])
            orphan["simulationId"] = "SIM:ORPHAN"
            orphan["sequence"] = 0
            orphan["eventId"] = "SIM:ORPHAN:0000"
            events.append(orphan)
            _write_jsonl(root / POLICY_EVENTS_FILENAME, events)
            self._refresh_summary_hashes(root)
            with self.assertRaises(PolicySimulationIntegrityError):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_02_arbitrary_simulation_id_rejected_even_if_events_rewritten(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            sims, events = self._rows(root)
            sim = self._sim(sims, "NO_OP_V1")
            old_id = sim["simulationId"]
            new_id = "SIM:ARBITRARY"
            sim["simulationId"] = new_id
            for event in self._events_for(events, old_id):
                event["simulationId"] = new_id
                event["eventId"] = f"{new_id}:{event['sequence']:04d}"
            _write_jsonl(root / POLICY_SIMULATIONS_FILENAME, sims)
            _write_jsonl(root / POLICY_EVENTS_FILENAME, events)
            self._refresh_summary_hashes(root)
            with self.assertRaises(Exception):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_03_simulation_symbol_source_binding(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            sims, _ = self._rows(root)
            self._sim(sims, "NO_OP_V1")["symbol"] = "MUTATEDUSDT"
            _write_jsonl(root / POLICY_SIMULATIONS_FILENAME, sims); self._refresh_summary_hashes(root)
            with self.assertRaises(Exception):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_04_simulation_entry_time_source_binding(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            sims, _ = self._rows(root)
            self._sim(sims, "NO_OP_V1")["entryTimeMs"] += 1
            _write_jsonl(root / POLICY_SIMULATIONS_FILENAME, sims); self._refresh_summary_hashes(root)
            with self.assertRaises(Exception):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_05_simulation_entry_price_source_binding_even_if_leg_is_rewritten(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            sims, _ = self._rows(root)
            sim = self._sim(sims, "NO_OP_V1")
            sim["entryPrice"] = 90.0
            sim["legSummaries"][0]["entryPrice"] = 90.0
            _write_jsonl(root / POLICY_SIMULATIONS_FILENAME, sims); self._refresh_summary_hashes(root)
            with self.assertRaises(Exception):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_06_persisted_sim_execution_config_must_match_loader_config(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            sims, events = self._rows(root)
            sim = self._sim(sims, "NO_OP_V1")
            old_id = sim["simulationId"]
            bad = PolicySimulationConfig(
                source_interval_minutes=30,
                tracked_horizon_minutes=240,
                ambiguity_policy=config.ambiguity_policy,
                allow_partials=config.allow_partials,
                allow_short=config.allow_short,
                cost_model=config.cost_model,
                entry_bps=config.entry_bps,
                exit_bps=config.exit_bps,
            )
            sim["executionConfig"] = bad.to_dict()
            sim["executionConfigHash"] = policy_execution_config_hash(bad)
            new_id = deterministic_simulation_id(sim["lifecycleId"], sim["policyConfigHash"], sim["executionConfigHash"])
            sim["simulationId"] = new_id
            for event in self._events_for(events, old_id):
                event["simulationId"] = new_id
                event["eventId"] = f"{new_id}:{event['sequence']:04d}"
            _write_jsonl(root / POLICY_SIMULATIONS_FILENAME, sims)
            _write_jsonl(root / POLICY_EVENTS_FILENAME, events)
            self._refresh_summary_hashes(root)
            with self.assertRaises(PolicySimulationIntegrityError):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_07_policy_decision_id_is_deterministic(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            _, events = self._rows(root)
            event = next(e for e in events if e["eventType"] == EVENT_POLICY_DECISION)
            event["metadata"]["decisionId"] = "DEC:ARBITRARY"
            _write_jsonl(root / POLICY_EVENTS_FILENAME, events); self._refresh_summary_hashes(root)
            with self.assertRaises(Exception):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_08_policy_decision_observed_time_source_binding(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            _, events = self._rows(root)
            event = next(e for e in events if e["eventType"] == EVENT_POLICY_DECISION)
            event["decisionObservedAtMs"] += 1
            _write_jsonl(root / POLICY_EVENTS_FILENAME, events); self._refresh_summary_hashes(root)
            with self.assertRaises(Exception):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_09_market_exit_event_time_must_equal_execution_time(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            sims, events = self._rows(root)
            sim = self._sim(sims, "SCRIPTED_EXIT_T30")
            group = self._events_for(events, sim["simulationId"])
            exit_event = next(e for e in group if e["eventType"] == EVENT_MARKET_EXIT)
            closed = next(e for e in group if e["eventType"] == EVENT_POSITION_CLOSED)
            exit_event["eventTimeMs"] += 123
            closed["eventTimeMs"] += 123
            _write_jsonl(root / POLICY_EVENTS_FILENAME, events); self._refresh_summary_hashes(root)
            with self.assertRaises(Exception):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_10_order_updated_decision_time_binding(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            _, events = self._rows(root)
            event = next(e for e in events if e["eventType"] == EVENT_ORDER_UPDATED)
            event["decisionObservedAtMs"] += 1
            _write_jsonl(root / POLICY_EVENTS_FILENAME, events); self._refresh_summary_hashes(root)
            with self.assertRaises(Exception):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_11_initial_position_before_state_is_exact(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            _, events = self._rows(root)
            initial = next(e for e in events if e["sequence"] == 0 and e["eventType"] == EVENT_POSITION_OPENED)
            initial["positionStateBefore"] = "LONG_OPEN"
            _write_jsonl(root / POLICY_EVENTS_FILENAME, events); self._refresh_summary_hashes(root)
            with self.assertRaises(Exception):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_12_initial_position_fraction_is_exact(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            _, events = self._rows(root)
            initial = next(e for e in events if e["sequence"] == 0 and e["eventType"] == EVENT_POSITION_OPENED)
            initial["fraction"] = 0.5; initial["remainingFraction"] = 0.5
            _write_jsonl(root / POLICY_EVENTS_FILENAME, events); self._refresh_summary_hashes(root)
            with self.assertRaises(Exception):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_13_non_decision_event_metadata_future_key_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            _, events = self._rows(root)
            initial = next(e for e in events if e["sequence"] == 0 and e["eventType"] == EVENT_POSITION_OPENED)
            initial["metadata"] = {"futureShortMfe60m": 99}
            _write_jsonl(root / POLICY_EVENTS_FILENAME, events); self._refresh_summary_hashes(root)
            with self.assertRaises(Exception):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_14_tpsl_metadata_extra_future_key_rejected(self):
        scenario = {
            "scenarioId": "TP_HIT", "basis": tp_sl.SCENARIO_BASIS_PERCENT,
            "takeProfitValue": 1.0, "stopLossValue": 0.5,
            "timeStopMinutes": 240, "maxHoldingMinutes": 240,
        }
        features, derived = mutated_source(
            bar_mutations={15: {"open_price": 100.0, "high": 101.2, "low": 99.8, "close": 100.0}}
        )
        _, events = simulate_policy_for_lifecycle(features, derived, FixedTpSlPolicyAdapter(scenario))
        hit = copy.deepcopy(next(e for e in events if e["eventType"] == EVENT_TAKE_PROFIT_HIT))
        hit["metadata"]["futureShortMfe60m"] = 99
        with self.assertRaises(ValueError):
            validate_policy_event_record(hit)

    def test_15_position_closed_must_match_preceding_fill(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            sims, events = self._rows(root)
            sim = self._sim(sims, "SCRIPTED_EXIT_T30")
            group = self._events_for(events, sim["simulationId"])
            closed = next(e for e in group if e["eventType"] == EVENT_POSITION_CLOSED)
            closed["price"] += 0.1
            _write_jsonl(root / POLICY_EVENTS_FILENAME, events); self._refresh_summary_hashes(root)
            with self.assertRaises(Exception):
                load_and_validate_policy_simulation_outputs(run_dir=root, config=config)

    def test_16_all_frozen_stage7_events_still_pass(self):
        with tempfile.TemporaryDirectory() as td:
            root, config = self._prepare(td)
            sims, events, summary = load_and_validate_policy_simulation_outputs(run_dir=root, config=config)
            self.assertEqual(len(sims), 5)
            self.assertEqual(len(events), sum(sim["eventCount"] for sim in sims))
            self.assertEqual(summary["simulationCount"], 5)


if __name__ == "__main__":
    unittest.main()
