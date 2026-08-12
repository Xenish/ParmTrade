"""Explicit offline CLI for Stage-7 policy simulation/evaluation."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from post_entry_research.policy_simulator.batch import run_policy_simulation_batch
from post_entry_research.policy_simulator.evaluation import run_policy_evaluation_batch
from post_entry_research.policy_simulator.policies import FixedTpSlPolicyAdapter, NoOpPolicy


def _load_policy(path: str | None):
    if path is None:
        return NoOpPolicy()
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or set(payload) - {"policyId", "scenario", "ambiguousPolicy"}:
        raise ValueError("Policy config unknown key içeriyor.")
    policy_id = payload.get("policyId")
    if policy_id == "NO_OP_V1":
        if set(payload) != {"policyId"}:
            raise ValueError("NO_OP_V1 yalnız policyId kabul eder.")
        return NoOpPolicy()
    if policy_id == "FIXED_TPSL_PARITY_V1":
        if not isinstance(payload.get("scenario"), dict):
            raise ValueError("FIXED_TPSL_PARITY_V1 scenario gerektirir.")
        return FixedTpSlPolicyAdapter(
            payload["scenario"], ambiguous_policy=payload.get("ambiguousPolicy", "CONSERVATIVE")
        )
    raise ValueError(f"Desteklenmeyen Stage7 CLI policyId: {policy_id}")


def main() -> int:
    parser = argparse.ArgumentParser(description="ParmTrade Stage-7 offline policy simulator")
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--policy-config", default=None)
    parser.add_argument("--evaluate", action="store_true")
    args = parser.parse_args()
    policy = _load_policy(args.policy_config)
    summary = run_policy_simulation_batch(run_dir=args.run_dir, policies=(policy,))
    result = {"simulationSummary": summary}
    if args.evaluate:
        result["evaluationCount"] = len(run_policy_evaluation_batch(run_dir=args.run_dir))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
