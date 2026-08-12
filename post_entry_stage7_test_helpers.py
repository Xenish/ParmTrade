from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

from post_entry_phase_adapter import MainMarketPhaseReplayAdapter
from post_entry_research.derived import build_post_entry_derived_rows

ROOT = Path(__file__).resolve().parent
STAGE4_FIX = ROOT / "fixtures/post_entry_stage4_example_v1"
STAGE5_FIX = ROOT / "fixtures/post_entry_stage5_derived_v1"
STAGE6_FIX = ROOT / "fixtures/post_entry_stage6_future_labels_v1"


def load_jsonl(path: str | Path):
    path = Path(path)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_sources():
    return (
        load_jsonl(STAGE4_FIX / "post_entry_feature_path.jsonl"),
        load_jsonl(STAGE5_FIX / "post_entry_derived_path.jsonl"),
    )


def raw_map():
    return {row["marketStructureRef"]: row for row in load_jsonl(STAGE4_FIX / "post_entry_market_structure_raw.jsonl")}


def copy_stage45_inputs(target: str | Path):
    target = Path(target); target.mkdir(parents=True, exist_ok=True)
    for name in ("post_entry_feature_path.jsonl", "post_entry_market_structure_raw.jsonl"):
        shutil.copy2(STAGE4_FIX / name, target / name)
    for name in ("post_entry_derived_path.jsonl", "post_entry_derived_summary.json"):
        shutil.copy2(STAGE5_FIX / name, target / name)


def copy_stage6_inputs(target: str | Path):
    target = Path(target); target.mkdir(parents=True, exist_ok=True)
    for name in ("post_entry_future_labels.jsonl", "post_entry_future_labels_summary.json"):
        shutil.copy2(STAGE6_FIX / name, target / name)


def copy_stage456_inputs(target: str | Path):
    copy_stage45_inputs(target); copy_stage6_inputs(target)


def update_bar(row: dict, *, open_price=None, high=None, low=None, close=None):
    bar = row["latestClosed15mBar"]
    features = row["features"]
    if open_price is not None:
        bar["open"] = float(open_price); features["latestOpen"] = float(open_price)
    if high is not None:
        bar["high"] = float(high); features["latestHigh"] = float(high)
    if low is not None:
        bar["low"] = float(low); features["latestLow"] = float(low)
    if close is not None:
        bar["close"] = float(close); features["latestClose"] = float(close)
        features["analysisPrice"] = float(close); features["currentPrice"] = float(close)
    if all(features.get(k) is not None for k in ("latestHigh", "latestLow", "latestOpen", "latestClose")):
        h, l, o, c = (float(features[k]) for k in ("latestHigh", "latestLow", "latestOpen", "latestClose"))
        if h < max(o, c, l) or l > min(o, c, h):
            raise ValueError("Requested synthetic OHLC invalid.")
        rng = h - l
        features["candleRange"] = rng
        if rng > 0:
            features["upperWickRatio"] = (h - max(o, c)) / rng
            features["lowerWickRatio"] = (min(o, c) - l) / rng
            features["closeLocation"] = (c - l) / rng
    return row


def rebuild_derived(features: list[dict]):
    return build_post_entry_derived_rows(features, raw_map(), phase_adapter=MainMarketPhaseReplayAdapter())


def mutated_source(*, bar_mutations: dict[int, dict] | None = None):
    features, _ = load_sources()
    features = copy.deepcopy(features)
    for minutes, kwargs in (bar_mutations or {}).items():
        row = next(r for r in features if r["minutesSinceEntry"] == minutes)
        update_bar(row, **kwargs)
    derived = rebuild_derived(features)
    return features, derived


def tp_sl_candles(features: list[dict]):
    result = []
    for row in features[1:]:
        b = row["latestClosed15mBar"]
        result.append([b["openTimeMs"], b["open"], b["high"], b["low"], b["close"], b.get("volume", 0), b["closeTimeMs"]])
    return result


def clone_lifecycle(features: list[dict], *, lifecycle_id: str, entry_price: float | None = None):
    rows = copy.deepcopy(features)
    for row in rows:
        row["lifecycleId"] = lifecycle_id
        row["pathSnapshotId"] = f"{lifecycle_id}:{row['analysisTimeMs']}"
        if entry_price is not None:
            row["entryPrice"] = float(entry_price)
    return rows


def frozen_stage7_config_and_policies():
    import tp_sl
    from post_entry_research.policy_simulator.config import PolicySimulationConfig
    from post_entry_research.policy_simulator.models import (
        ACTION_ENTER_SHORT, ACTION_EXIT_LONG, ACTION_EXIT_SHORT, ACTION_TAKE_PARTIAL_LONG,
        CAPABILITY_LONG_SHORT, PolicyAction,
    )
    from post_entry_research.policy_simulator.policies import FixedTpSlPolicyAdapter, NoOpPolicy, ScriptedPolicy
    features,_=load_sources(); by_m={r['minutesSinceEntry']:r['analysisTimeMs'] for r in features}
    fixed_scenario={
        'scenarioId':'PCT_TP1_SL0_5','basis':tp_sl.SCENARIO_BASIS_PERCENT,
        'takeProfitValue':1.0,'stopLossValue':0.5,'timeStopMinutes':240,'maxHoldingMinutes':240,
    }
    policies=(
        NoOpPolicy(),
        FixedTpSlPolicyAdapter(fixed_scenario),
        ScriptedPolicy({by_m[30]:(PolicyAction(ACTION_EXIT_LONG),)},policy_id='SCRIPTED_EXIT_T30'),
        ScriptedPolicy({
            by_m[30]:(PolicyAction(ACTION_TAKE_PARTIAL_LONG,fraction=.5),),
            by_m[60]:(PolicyAction(ACTION_EXIT_LONG),),
        },policy_id='SCRIPTED_PARTIAL_T30_EXIT_T60'),
        ScriptedPolicy({
            by_m[30]:(PolicyAction(ACTION_EXIT_LONG),),
            by_m[45]:(PolicyAction(ACTION_ENTER_SHORT),),
            by_m[90]:(PolicyAction(ACTION_EXIT_SHORT),),
        },policy_id='SCRIPTED_LONG_EXIT_SHORT_ENTRY',capability=CAPABILITY_LONG_SHORT),
    )
    return PolicySimulationConfig(allow_short=True), policies
